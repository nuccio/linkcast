# Runbook: the `dev` project with Terraform

**Only the maintainer runs it**, from their own terminal, in a new Terminal window, logged in with `gcloud` as the owner of the project. Never paste an id or the output of `plan` and `apply` on GitHub or in a session. `./terraform.sh` reads the values of `dev` itself. The modules, the two states, who owns what and `prod` are in [terraform.md](terraform.md).

## Applying a change

After the merge of a PR. A change of `infra/terraform/foundations/` uses `foundations`; a change of a [setting](terraform.md#changing-a-setting) uses `services`. Paste one block at a time.

### Foundations

```bash
cd ~/Dev/LinkCast && git switch main && git pull --ff-only && ./terraform.sh --env dev foundations plan
```

Expected: first the id of `dev`, then only the changes of the PR. **Stop** if it is another project, or if anything is destroyed or not expected.

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev foundations apply
```

It shows the plan again: compare it, then type `dev`. If it stops, see [If the `apply` stops](terraform.md#if-the-apply-stops). Then:

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev foundations plan
```

Expected: `No changes.`

### Services

```bash
cd ~/Dev/LinkCast && git switch main && git pull --ff-only && ./terraform.sh --env dev services plan
```

Expected: first the id of `dev`, then only the changes of the PR. **Stop** if it is another project, or if anything is destroyed or not expected.

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev services apply
```

It shows the plan again: compare it, then type `dev`. If it stops, see [If the `apply` stops](terraform.md#if-the-apply-stops). Then:

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev services plan
```

Expected: `No changes.`

## Going back in `dev`

- **If the `apply` stops halfway:** what was done stays in the state. A new `plan` holds only what is missing ([messages](terraform.md#if-the-apply-stops)).
- **A wrong setting:** apply from an earlier commit of `main`, then correct it with a PR.

  ```bash
  cd ~/Dev/LinkCast
  printf 'Commit of main: '; read -r COMMIT; git switch --detach "$COMMIT"
  ./terraform.sh --env dev services apply
  git switch main
  ```

- **After the `apply`:** a PR corrects the code, then [apply it](#applying-a-change). Only two settings of the first `apply` of #345 can also be undone at once, the deletion protection of Firestore and the two log exclusions as they were before: use a new Terminal window and load the values of `dev`. **Terraform sets them again at the next `apply`**, so the PR is still needed.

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

- **To leave Terraform:** stop using it, and in the console delete the folders `linkcast` (foundations) and `linkcast-services` (services) of the bucket `<project id>-tfstate`. The resources stay. **Never run `terraform destroy`.**
- The buckets and Firestore refuse to be deleted.

## A new `dev` project

There are no steps for the foundations yet: open an issue first, which writes them here. Their model is [Set up once](terraform.md#set-up-once) of `prod`: do not paste its blocks, because they act on `prod`. The services follow the foundations: [setup.md](setup.md#step-10-create-the-services). Then do what Terraform does not: [setup.md](setup.md), [pipeline.md](pipeline.md), [ui.md](ui.md) and [agents-access.md](agents-access.md).
