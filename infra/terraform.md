# Runbook: the `prod` project with Terraform

**For `dev`, open [terraform-dev.md](terraform-dev.md).**

This is the runbook of `prod` and of what the two environments share: the modules, the states, [who owns what](#who-owns-what), [Changing the foundations](#changing-the-foundations), [a setting](#changing-a-setting) and [a version](#changing-a-version).

Each environment has a GCP project of its own (#274). Its foundations are described once, in the module `infra/terraform/foundations/`: APIs, buckets, Firestore, BigQuery, Artifact Registry, service accounts and their grants, two secrets with no value, two log exclusions, a budget and the release trigger with its account. It creates no service: the settings of the services and of the workflow, and who may call each service, are a second module, `infra/terraform/services/`, with its own state. `prod` was created with the foundations (#276). `dev` existed before: it was [imported](terraform-dev.md), not created again (#345). A change reaches [`dev` first, then `prod`](#changing-the-foundations). Terraform also creates the site and the domains of [the website](website.md) (#291), in `prod` only.

**Only the maintainer runs it**, with `./terraform.sh`, from their own terminal, logged in with `gcloud` as the owner of the project. Sessions only format and validate the code. They never run `terraform.sh`, `plan` or `apply`.

`./terraform.sh --env dev|prod foundations|services plan|apply` reads the values itself and runs `init` each time against the state bucket of that environment. `plan` runs from any commit. `apply` needs a clean checkout at a commit of `main`: it shows the plan, asks you to type the environment name and applies that plan; with no changes it ends there.

**The raw `gcloud` blocks of "Set up once" need a new Terminal window for each environment, closed at the end.** The variables stay in it: a command for the other one typed there would act on the wrong project. The default `gcloud` project stays `dev`, and no command below changes it.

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
| `infra/terraform/services/` | The services and the workflow, valid for any environment |
| `infra/terraform/services-dev/`, `services-prod/` | For each: `main.tf`, `imports.tf`, the lock file |
| `terraform.sh` | The one way to run `plan` and `apply`, except [step 7 of the website](website.md#7-set-the-dns-records) |
| `config/dev/gcp.env` | The real values of `dev`. Git ignores it |
| `config/dev/gcp.example.env` | Its template |
| `config/dev/app.env` | The names of `dev` |
| `config/prod/gcp.env` | The real values of `prod`. Git ignores it |
| `config/prod/gcp.example.env` | Its template |
| `config/prod/app.env` | The names of the service accounts and of the secrets. Terraform reads them there |

The code is deployed into the services with `deploy.sh` ([prod-deploy.md](prod-deploy.md)). The release trigger holds a copy of its step, `foundations/release.sh`: a change of it reaches a project with an `apply` of the foundations.

The credentials are a token of your `gcloud` login, which `terraform.sh` gives to Terraform only. It lasts one hour and is written in no file.

Each environment has two states, in the bucket `<project id>-tfstate` of its own project: the foundations (folder `linkcast`) and the services (folder `linkcast-services`), so a plan of the services cannot touch the data. They hold no secret value. They do hold the project id, the billing account, the bucket names and the addresses of the accounts, as do a saved plan and the output of `plan` and `apply`: **never paste them on GitHub or in a session**. For an error, copy only its message, without the ids.

## Who owns what

| What | Owner |
|---|---|
| Variables, account, memory, CPU, instances, concurrency, timeout; variables and account of the workflow | Terraform |
| Who may call a service (`roles/run.invoker`), IAP on for the page | Terraform |
| Image of each service, source of the workflow and its label `commit` | `deploy.sh`, run by the release trigger or on the Mac |
| Release trigger of Cloud Build, its account and grants | Terraform |
| Ingress of the feed and of the entry | `linkcast-ctl start` and `stop` |
| Who may open the page | `linkcast-ctl user` |
| OAuth client of IAP, values of the secrets | the maintainer, by hand |
| Tag and GitHub release | the maintainer, in the browser |

Terraform ignores the images, the source of the workflow and the ingress of those two services: an `apply` changes no code and opens nothing that `stop` closed. The services have deletion protection. A new service starts with a sample image, until `deploy.sh` puts the code in.

## Changing a setting

The values of `config/<env>/app.env`, the custom domains of `gcp.env` and the module `infra/terraform/services/` reach a service only with an `apply` of the services, not with a deploy.

1. A PR changes the setting. It is never deployed from its branch: `deploy.sh` refuses.
2. After the merge, apply it in `dev` ([terraform-dev.md](terraform-dev.md)). A session then deploys `main` and runs `verify`.
3. `prod` gets it with the next release ([prod-deploy.md](prod-deploy.md#every-release)).

A `main` that holds a setting not yet applied in `dev`: the session asks the maintainer to apply first.

## `prod`: import the services, once

For #350, only after the same has worked in `dev` ([terraform-dev.md](terraform-dev.md)). `config/prod/gcp.env` must hold the custom domains that the services use today.

First the foundations, which keep 10 images of each name in `prod`:

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
./terraform.sh --env prod foundations apply
```

Expected: `1 to change`, the cleanup policy of the repository, the 16 additions of [the release trigger](prod-deploy.md#the-first-time) if they are not applied yet, and nothing else. Type `prod`. Then the services:

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env prod services plan
```

Expected: `9 to import, 10 to add, 0 to destroy` (9 grants and the workflow, which shows `will be created` although it exists: it is only a plan), and no kind of change that `dev` did not show. **Stop** if anything is destroyed or replaced, `iap_enabled` turns false, an environment variable disappears or an account changes. **Stop** also if `PAGE_URL`, `FEED_URL` or `ENTRY_URL` changes: a `*_DOMAIN` line is missing in `config/prod/gcp.env`.

**The provider cannot import a workflow**, so `linkcast-episode-prod` is deleted and the `apply` creates it again. For some minutes no article can be sent and the feed does not answer. Delete it only when the `plan` has been read and is right, then go straight on to the `apply`.

Close the two public services (type `prod`):

```bash
cd ~/Dev/LinkCast
./linkcast-ctl.sh stop --env prod
```

Expected: `linkcast-entry-prod: ingress internal` and `linkcast-feed-prod: ingress internal`.

Look for running executions, and for local changes, which would stop the `apply` after the deletion:

```bash
cd ~/Dev/LinkCast
git status --short
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  gcloud workflows executions list linkcast-episode-prod --filter="state=(ACTIVE QUEUED)" --project "$PROJECT_ID" --location "$REGION"
)
```

Expected: only `Listed 0 items.` If an execution is listed, wait and run it again. If a file is listed, move it away first: `terraform.sh apply` refuses a checkout that is not clean.

Delete the workflow. **It cannot be undone.** Only its execution history in the Workflows console is lost, which Google keeps 90 days; episodes, links, users and the history in BigQuery stay. Compare the id printed first before you answer: Enter confirms, `n` keeps the workflow.

```bash
cd ~/Dev/LinkCast
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  echo "$PROJECT_ID"
  gcloud workflows delete linkcast-episode-prod --project "$PROJECT_ID" --location "$REGION"
)
```

Expected: the id of `prod`, the question, then the workflow is deleted.

Apply:

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env prod services apply
```

It shows the plan again: compare it, then type `prod`. Expected: `9 imported, 10 added, 0 destroyed`. The line also has a `changed` count, the same as in the `plan`.

- If it says that the workflow already exists (`409`), it was not deleted: delete it and apply again.
- If it fails after the deletion, the workflow is missing and no episode can be produced until an `apply` succeeds. Correct the cause and repeat it; the services stay closed.

Open the services:

```bash
cd ~/Dev/LinkCast && ./linkcast-ctl.sh start --env prod
```

Expected: `linkcast-entry-prod: ingress all` and `linkcast-feed-prod: ingress all`.

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env prod services plan
```

Expected: `No changes.`

Then release as in [prod-deploy.md](prod-deploy.md#every-release).

**Going back.** Before the deletion of the workflow nothing changed: open the services with `./linkcast-ctl.sh start --env prod`. After it there is no old workflow to go back to, only a new `apply`. A service, after this first `apply` only: move its traffic to the previous revision. A later deploy does not move it back; the next `apply` does.

```bash
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  printf 'Service: '; read -r SERVICE
  gcloud run revisions list --service "$SERVICE" --project "$PROJECT_ID" --region "$REGION"
  printf 'Revision: '; read -r REVISION
  gcloud run services update-traffic "$SERVICE" --to-revisions="$REVISION=100" --project "$PROJECT_ID" --region "$REGION"
)
```

For a later wrong setting, see [Going back](prod-deploy.md#going-back). To leave Terraform, delete the folder `linkcast-services` of the state bucket in the console; the services stay. **Never run `terraform destroy`.**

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

The complete file, as in its template `config/prod/gcp.example.env`. Step 5 adds `BILLING_ACCOUNT`. Add the three `WEBSITE_` lines by hand before the first `plan`: [the website](website.md#2-load-the-values) says what they hold. `TEST_USER` is added by hand too, before the first [`verify`](ctl.md#verifying-an-environment).

```text
PROJECT_ID="<PROJECT_ID>"
REGION="europe-west1"
BUCKET_NAME="<BUCKET_NAME>"
PIPELINE_BUCKET="<PIPELINE_BUCKET>"
BILLING_ACCOUNT="<BILLING_ACCOUNT>"
TEST_USER="<TEST_USER>"
WEBSITE_SITE_ID="<WEBSITE_SITE_ID>"
WEBSITE_DOMAIN="<WEBSITE_DOMAIN>"
WEBSITE_REDIRECT_DOMAINS="<WEBSITE_REDIRECT_DOMAINS>"
```

The template also has the three optional [custom domains](ui.md#custom-domains-the-maintainer). The services use them (`PAGE_URL`, `FEED_URL`, `ENTRY_URL`): a missing line moves the page back to the Cloud Run addresses at the next apply.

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
gcloud services enable aiplatform.googleapis.com artifactregistry.googleapis.com bigquery.googleapis.com billingbudgets.googleapis.com cloudbuild.googleapis.com firestore.googleapis.com iam.googleapis.com iap.googleapis.com run.googleapis.com secretmanager.googleapis.com speech.googleapis.com texttospeech.googleapis.com workflowexecutions.googleapis.com workflows.googleapis.com --project "$PROJECT_ID"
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

The foundations of `prod`. The services follow them, with [prod-deploy.md](prod-deploy.md).

### 1. Update the checkout

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
git status --short
```

Expected: `main` is up to date and `git status --short` prints nothing.

### 2. Read the plan

It changes nothing in the project.

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env prod foundations plan
```

Expected: first the id of `prod`, then `Plan: 70 to add, 0 to change, 0 to destroy.` Of these, 8 are [the website](website.md): do its steps 1 and 3 first. **Firebase cannot be removed from a project afterwards.** Look for:

- [ ] `0 to destroy`, and nothing to change.
- [ ] Every `project` is the id of `prod`.
- [ ] Every location is `europe-west1`; the two buckets show it in capitals, `EUROPE-WEST1`.
- [ ] No service account has `agent` in its name.
- [ ] No `google_secret_manager_secret_version`.

If a line differs, do not go on.

### 3. Apply

**The locations of Firestore and of the buckets cannot change afterwards.** Cost: close to nothing while the project is empty.

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env prod foundations apply
```

It shows the plan again and asks you to type `prod`. Expected: `Apply complete! Resources: 70 added, 0 changed, 0 destroyed.`

### 4. Check that nothing is left to do

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env prod foundations plan
```

Expected: `No changes. Your infrastructure matches the configuration.`

## If the `apply` stops

What was created stays, and the state records it. Repeat the `apply`: the new plan holds only what is missing. On a new project this can happen while an API is still being enabled.

**For `dev`, use [terraform-dev.md](terraform-dev.md) instead:** the blocks here act on `prod`.

| Message | Cause | What to do |
|---|---|---|
| `SERVICE_DISABLED`, or an API "has not been used in project" | The API was enabled a moment ago | Wait 5 minutes, then `apply` again |
| Service account "does not exist" | A new account takes a moment to be visible | The same |
| `401`, invalid credentials | The token expired, or `gcloud` is not logged in | `gcloud auth login`, then `apply` again |
| `403` on the budget | Your account does not administer the billing account, or the billing project is wrong | Check the `BILLING_ACCOUNT` line of the file. Then open an issue |
| `409` on a bucket | The name is taken by someone else | Change that name in the file, then `apply` again |
| `Saved plan is stale` | Something changed after the plan | `apply` again |
| `Error acquiring the state lock` | An earlier run was interrupted | Make sure no other run is open. Then, in the folder of that part under `infra/terraform/`, `terraform force-unlock` with the id in the message, preceded by `GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token)` |

## Going back

**The blocks of this section delete the project. They are never part of a normal run.**

- **A small mistake:** a PR corrects the code, then `apply`. The buckets and Firestore refuse to be deleted.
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

## Changing the foundations

A change is made once, in `infra/terraform/foundations/`.

1. After the merge, apply it in `dev` ([terraform-dev.md](terraform-dev.md#7-read-the-plan)).
2. Check `dev`: a second `plan` says `No changes`, and `linkcast-ctl verify --env dev` passes.
3. Only then run `./terraform.sh --env prod foundations apply`.

The counts in this runbook are for the first run: read each plan.

## Changing a version

Terraform and the providers are pinned, and updated by hand with an issue. There are four roots: `infra/terraform/dev`, `prod`, `services-dev` and `services-prod`, each with the version in its `main.tf` and its lock file. The version and the SHA-256 of Terraform are also in `.github/workflows/tests.yml` and step 9 above. Remake the four lock files for both platforms, with `terraform providers lock -platform=darwin_arm64 -platform=linux_amd64` in each folder.

The image of the step of the release trigger is in `infra/terraform/foundations/release.tf`: the `-slim` image of the Google Cloud CLI, pinned by version and digest. It is updated by hand, with an issue, and reaches a project with an `apply` of the foundations.
