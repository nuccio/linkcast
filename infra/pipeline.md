# Runbook: the pipeline (walking skeleton of #111)

This runbook creates what the walking skeleton of the core workflow needs in the GCP project, deploys the `dev` environment and checks it. The design is in [docs/core-workflow.md](../docs/core-workflow.md). **The maintainer runs it by hand**, from Cloud Shell and, for the deploy, from Terminal.app on the Mac. Sessions never run any of it.

It uses the variables of [setup.md](setup.md) and one more, `PIPELINE_BUCKET`: a globally unique bucket name you choose, added to your local `setup.sh` (see `infra/env.example.sh`). Two values are read from GCP into the shell and never written in a file: `ENTRY_URL` and `EXECUTION`. Nothing real is written in this repository. In a new Cloud Shell session:

```bash
cd linkcast && source setup.sh
gcloud config set project "$PROJECT_ID"
gcloud config set run/region "$REGION"
```

## Pipeline 1: Enable the APIs

```bash
gcloud services enable workflows.googleapis.com bigquery.googleapis.com
```

Expected: `Operation "operations/..." finished successfully.` Cloud Run, Artifact Registry and Firestore are enabled by the runbook of #1. The deploy script enables Cloud Build for the run and disables it again.

## Pipeline 2: Bucket

```bash
gcloud storage buckets create "gs://$PIPELINE_BUCKET" \
  --location="$REGION" \
  --uniform-bucket-level-access \
  --public-access-prevention
```

Expected: a `Creating` line with your bucket name. The bucket is private. Its files are named `<environment>/<folder>/<link id>.txt`.

## Pipeline 3: BigQuery dataset and table

```bash
bq --location="$REGION" mk --dataset "${PROJECT_ID}:linkcast"
bq mk --table "${PROJECT_ID}:linkcast.step_runs" src/linkcast/pipeline/step_runs.schema.json
```

Expected: `Dataset ... successfully created` and `Table ... successfully created`.

## Pipeline 4: Service accounts and IAM

Three accounts, no keys:

```bash
gcloud iam service-accounts create linkcast-entry --display-name="LinkCast entry function"
gcloud iam service-accounts create linkcast-workflow --display-name="LinkCast workflow"
gcloud iam service-accounts create linkcast-step --display-name="LinkCast pipeline steps"
```

The grants, and nothing else:

```bash
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:linkcast-entry@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/workflows.invoker"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:linkcast-entry@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/datastore.user"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:linkcast-workflow@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/datastore.user"
gcloud storage buckets add-iam-policy-binding "gs://$PIPELINE_BUCKET" \
  --member="serviceAccount:linkcast-workflow@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/storage.objectUser"
gcloud storage buckets add-iam-policy-binding "gs://$PIPELINE_BUCKET" \
  --member="serviceAccount:linkcast-step@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/storage.objectUser"
```

Expected: the updated policies list each binding. The entry needs `roles/datastore.user` for the daily counter of #14 (`daily_limits/<environment>-<YYYY-MM-DD>` in Firestore). If the pipeline was set up before #14, run that one grant once, before the next deploy.

The `bq` CLI cannot set dataset permissions in this project (it fails with "This feature requires allowlisting"), so grant the role on the dataset `linkcast` in the Google Cloud console:

1. Open BigQuery, then Explorer, expand the project and select the dataset `linkcast`.
2. Click Sharing, then Permissions, then Add principal.
3. Principal: `linkcast-workflow@<PROJECT_ID>.iam.gserviceaccount.com`.
4. Role: BigQuery Data Editor.
5. Click Save.

Check:

```bash
bq show --format=prettyjson "${PROJECT_ID}:linkcast"
```

Expected: an entry in `access` for `linkcast-workflow@...` with role `WRITER` (or `roles/bigquery.dataEditor`).

The role `roles/run.invoker` of the workflow account on each step service is granted in "Pipeline 6", after the first deploy creates the services.

## Pipeline 5: Deploy the environment

On the Mac, in your own terminal, logged in with `gcloud`, from the checkout with `setup.sh` (it must hold `PIPELINE_BUCKET`). The script never logs in or out:

```bash
./pipeline-deploy.sh dev
```

To deploy only some parts, name them after the environment: `workflow`, `entry` or `step:<name>` (one of `extraction`, `translation`, `audio`, `mp3`, `feed`), for example `./pipeline-deploy.sh dev workflow step:mp3`. An unknown part is refused before anything runs. Cloud Build is enabled only when a step image is built or the entry function is deployed (its deploy from source uses it). The rest of this section describes a run with no part, which deploys everything.

The script takes the latest `main`, asks you to type `deploy`, builds the five step images with Cloud Build, deploys the five step services (`linkcast-step-<step>-dev`) with the limits of `config/dev.env`, the workflow `linkcast-episode-dev` and the function `linkcast-entry-dev`, then disables Cloud Build again and deletes the buckets that Google creates along the way: the Cloud Build source buckets and the regional logs bucket (named with the project number) after a run that built an image, and the bucket `run-sources-<project id>-<region>` of the function's uploaded source after a run that deployed the function. The deploy of the function from source also creates an Artifact Registry repository `cloud-run-source-deploy`, which the script leaves in place (the teardown removes it). If the cleanup fails, finish it as in "Updating the service" of [setup.md](setup.md#updating-the-service).

## Pipeline 6: Let the workflow call the steps

After the first deploy, once:

```bash
for step in extraction translation audio mp3 feed; do
  gcloud run services add-iam-policy-binding "linkcast-step-$step-dev" \
    --region="$REGION" \
    --member="serviceAccount:linkcast-workflow@${PROJECT_ID}.iam.gserviceaccount.com" \
    --role="roles/run.invoker"
done
```

Expected: the updated policy of each service. Nobody else can call the steps.

## Pipeline 7: Checks from Cloud Shell

Read the address of the entry and send a link:

```bash
ENTRY_URL=$(gcloud run services describe linkcast-entry-dev --region="$REGION" --format='value(status.url)')
curl -s -X POST -H "Authorization: Bearer $(gcloud auth print-identity-token)" -H "Content-Type: application/json" -d '{"url":"https://example.com/skeleton","brief":"Skeleton test"}' "$ENTRY_URL/links"
```

Expected: `{"execution":"<execution id>"}` with status `202`. Set `EXECUTION` to that id, then:

```bash
bq query --use_legacy_sql=false "SELECT time, link_id, step, event, attempt, output FROM linkcast.step_runs WHERE execution = '$EXECUTION' ORDER BY time"
gcloud storage ls "gs://$PIPELINE_BUCKET/dev/**"
```

Checks of the skeleton:

- [ ] There are seven files with the link id, one in each of `request/`, `extraction/`, `translation/`, `audio/`, `mp3/`, `feed/` and `outcome/`. The `feed/` file has six lines, the request line and one per step, in order, and the `outcome/` file says `processed`.
- [ ] The tracking rows are `register` `done`, then `started` and `done` for each of the five steps, then `finish` `processed`.
- [ ] In the console, the Firestore document of the link has `status` `processed` and `stage` `feed`.
- [ ] A link with `mock_reject` in its URL has only the `request/` and `outcome/` files, and no step rows. Its rows are `register` `rejected` and `finish` `rejected`, and its `status` is `rejected`.
- [ ] A link with `?mock_fail=translation:permanent` in its URL has files up to `extraction/`, plus `outcome/`, which says it failed at `translation`. It has a `failed` row for `translation`, and its `status` is `failed`.
- [ ] Each step service has the limits of `config/dev.env`, maximum instances 1 and concurrency 1:

  ```bash
  gcloud run services describe linkcast-step-extraction-dev --region="$REGION" --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale",spec.template.spec.containerConcurrency)'
  ```

- [ ] The daily limit: the entry accepts `DAILY_EPISODE_LIMIT` links per calendar day in Rome (`50` in `config/dev.env`), counting the ones already sent today, and answers `429` with `{"error":"daily limit of 50 links reached"}` to the next, with no new execution. Send links until the first `429`:

  ```bash
  for n in $(seq 1 51); do curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $(gcloud auth print-identity-token)" -H "Content-Type: application/json" -d '{"url":"https://example.com/limit","brief":"Limit test"}' "$ENTRY_URL/links"; done
  ```

  Expected: `202` lines, then `429` from the fifty-first link of the day on. In the console, the Firestore document `daily_limits/dev-<today>` has `count` `50`. The counter restarts the next day; it is never reset by hand.
- [ ] The entry runs one request at a time on one instance:

  ```bash
  gcloud run services describe linkcast-entry-dev --region="$REGION" --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale",spec.template.spec.containerConcurrency)'
  ```

  Expected: `1` and `1`.
- [ ] The budget with alerts of step 1 of [setup.md](setup.md#step-1-budget-with-alerts) exists (V4): it is the second safety net behind the daily limit.
- [ ] Three links sent at once all end as `processed`. Some step rows may show a transient `failed` (`429`, step busy) followed by a `done`.
- [ ] A link with `?mock_fail=audio:transient` has, for `audio`, a `started` and a `failed` (transient) row for attempt 1, then `started` and `done` for attempt 2. The run ends as `processed`.

## Sending links from the digest

The daily digest sends its links to the entry with `scripts/send-link.sh`, which needs the API secret and the address of the entry on the Mac. [digest-sender.md](digest-sender.md) sets it up.

## Pipeline teardown

Only if you want to remove the skeleton:

```bash
for step in extraction translation audio mp3 feed; do
  gcloud run services delete "linkcast-step-$step-dev" --region="$REGION" --quiet
done
gcloud run services delete linkcast-entry-dev --region="$REGION" --quiet
gcloud workflows delete linkcast-episode-dev --location="$REGION" --quiet
bq rm -r -f --dataset "${PROJECT_ID}:linkcast"
gcloud storage rm --recursive "gs://${PIPELINE_BUCKET:?}"
gcloud artifacts repositories delete cloud-run-source-deploy --location="$REGION" --quiet
gcloud iam service-accounts delete "linkcast-entry@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
gcloud iam service-accounts delete "linkcast-workflow@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
gcloud iam service-accounts delete "linkcast-step@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
```

The Firestore documents of the collection `links` are deleted from the console.
