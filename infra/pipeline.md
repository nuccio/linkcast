# Runbook: the pipeline (walking skeleton of #111)

This runbook creates what the walking skeleton of the core workflow needs in the GCP project, deploys the `dev` environment and checks it. The design is in [docs/core-workflow.md](../docs/core-workflow.md). **The maintainer runs it by hand**, from Cloud Shell and, for the deploy, from Terminal.app on the Mac. Sessions never run any of it.

It uses the variables of [setup.md](setup.md) and one more, `PIPELINE_BUCKET`: a globally unique bucket name you choose, added to your local `setup.sh` (see `infra/env.example.sh`). Three values are read from GCP into the shell and never written in a file: `ENTRY_URL`, `API_SECRET` and `EXECUTION`. Nothing real is written in this repository. In a new Cloud Shell session:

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

### The API secret (#3)

The entry is public and checks a token itself (D19). One secret per environment, `linkcast-api-secret-dev` and `linkcast-api-secret-prod`, in Secret Manager. Generate it in Cloud Shell without printing it, and do this before the deploy, which reads it:

```bash
gcloud services enable secretmanager.googleapis.com
openssl rand -base64 32 | tr -d '\n' | gcloud secrets create linkcast-api-secret-dev --data-file=- --replication-policy=automatic
gcloud secrets add-iam-policy-binding linkcast-api-secret-dev \
  --member="serviceAccount:linkcast-entry@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

For `prod`, the same with `prod` in the names. Expected: `Created version [1] of the secret` and the updated policy of the secret. The role is granted on the secret, never on the project, so the entry of an environment reads only its own secret. The secret only lets a caller add links: the entry has no route that reads, lists or deletes anything. Its value is never written in the repository and never printed; the script of #131 reads it into a local file.

## Pipeline 5: Deploy the environment

On the Mac, in your own terminal, logged in with `gcloud`, from the checkout with `setup.sh` (it must hold `PIPELINE_BUCKET` and `BUCKET_NAME`). The script never logs in or out:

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

The entry is the one public service. `pipeline-deploy.sh` deploys it with `--allow-unauthenticated`; check that the invoker `allUsers` is on it, and add it if an organisation policy stopped the deploy from doing so:

```bash
gcloud run services add-iam-policy-binding linkcast-entry-dev \
  --region="$REGION" --member="allUsers" --role="roles/run.invoker"
```

Expected: the updated policy with `allUsers` as `roles/run.invoker`. Without the token the function answers `401`, so a public address alone starts nothing.

## Pipeline 7: Checks from Cloud Shell

These checks apply to a deployment whose steps are all in `MOCK_STEPS` (`prod`, or `dev` with `MOCK_STEPS` set to all five steps): the short example page, the mock lines in the `feed/` file and `mock_fail` only work with mock code. The real run of `dev` is checked in "Pipeline 8".

Read the address of the entry and send a link:

```bash
ENTRY_URL=$(gcloud run services describe linkcast-entry-dev --region="$REGION" --format='value(status.url)')
API_SECRET=$(gcloud secrets versions access latest --secret=linkcast-api-secret-dev)
curl -s -X POST -H "Authorization: Bearer $API_SECRET" -H "Content-Type: application/json" -d '{"url":"https://example.com/skeleton","brief":"Skeleton test"}' "$ENTRY_URL/links"
```

The secret stays in the shell variable: do not echo it, and close the Cloud Shell session when you have finished.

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
- [ ] Each step service has the limits of `config/dev.env`, maximum instances 1 and concurrency 8:

  ```bash
  gcloud run services describe linkcast-step-extraction-dev --region="$REGION" --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale",spec.template.spec.containerConcurrency)'
  ```

- [ ] The daily limit: the entry accepts `DAILY_EPISODE_LIMIT` links per calendar day in Rome (`50` in `config/dev.env`), counting the ones already sent today, and answers `429` with `{"error":"daily limit of 50 links reached"}` to the next, with no new execution. Send links until the first `429`:

  ```bash
  for n in $(seq 1 51); do curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $API_SECRET" -H "Content-Type: application/json" -d '{"url":"https://example.com/limit","brief":"Limit test"}' "$ENTRY_URL/links"; done
  ```

  Expected: `202` lines, then `429` from the fifty-first link of the day on. In the console, the Firestore document `daily_limits/dev-<today>` has `count` `50`. The counter restarts the next day; it is never reset by hand.
- [ ] The entry runs one request at a time on one instance:

  ```bash
  gcloud run services describe linkcast-entry-dev --region="$REGION" --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale",spec.template.spec.containerConcurrency)'
  ```

  Expected: `1` and `1`.
- [ ] The token is required. A call with no `Authorization` header, and one with a wrong value, answer `401` with `{"error":"unauthorized"}`, start no execution and are not counted against the daily limit:

  ```bash
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Content-Type: application/json" -d '{"url":"https://example.com/token","brief":"No token"}' "$ENTRY_URL/links"
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer wrong" -H "Content-Type: application/json" -d '{"url":"https://example.com/token","brief":"Wrong token"}' "$ENTRY_URL/links"
  ```

  Expected: `401` twice. The `daily_limits/dev-<today>` counter does not change.
- [ ] Revocation. Add a new version of the secret, disable the old one, redeploy the entry, and check that the old value is rejected and the new one accepted:

  ```bash
  OLD_SECRET=$API_SECRET
  openssl rand -base64 32 | tr -d '\n' | gcloud secrets versions add linkcast-api-secret-dev --data-file=-
  gcloud secrets versions disable 1 --secret=linkcast-api-secret-dev
  ./pipeline-deploy.sh dev entry
  API_SECRET=$(gcloud secrets versions access latest --secret=linkcast-api-secret-dev)
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $OLD_SECRET" -H "Content-Type: application/json" -d '{"url":"https://example.com/token","brief":"Old token"}' "$ENTRY_URL/links"
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $API_SECRET" -H "Content-Type: application/json" -d '{"url":"https://example.com/token","brief":"New token"}' "$ENTRY_URL/links"
  ```

  Expected: `401`, then `202`. Run the deploy from Terminal.app on the Mac, not from Cloud Shell; `1` is the number of the version you disable. The entry reads the secret at start, so a redeploy is what makes it take the new version.
- [ ] The budget with alerts of step 1 of [setup.md](setup.md#step-1-budget-with-alerts) exists (V4): it is the second safety net behind the daily limit.
- [ ] Three links sent at once all end as `processed`. Some step rows may show a transient `failed` (`429`, step busy) followed by a `done`.
- [ ] A link with `?mock_fail=audio:transient` has, for `audio`, a `started` and a `failed` (transient) row for attempt 1, then `started` and `done` for attempt 2. The run ends as `processed`.

## Pipeline 8: Real steps (first round)

Issue #134 makes the five steps real in `dev` (`MOCK_STEPS` is empty in `config/dev.env`; `prod` keeps the mocks). The extraction downloads the page and takes its text, the translation uses Cloud Translation, the audio and mp3 steps use Cloud Text-to-Speech, and the feed step copies the episode into the feed bucket of [setup.md](setup.md) as `<FEED_PREFIX>/<link id>.mp3`, which the feed service lists. The steps need two more APIs and two more grants for `linkcast-step`. Text-to-Speech needs no IAM role. `$BUCKET_NAME` is the feed bucket of `setup.sh`; `pipeline-deploy.sh` reads it as data and passes it to the steps as `FEED_BUCKET`.

From Cloud Shell, once, before the deploy:

```bash
gcloud services enable translate.googleapis.com texttospeech.googleapis.com
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:linkcast-step@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/cloudtranslate.user"
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET_NAME" \
  --member="serviceAccount:linkcast-step@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/storage.objectUser"
```

Expected: the two APIs enabled and the updated policies with both bindings. The last grant lets the feed step write the episode in the feed bucket; the account has no other role on it.

Cost, a rough estimate to confirm on the price list (#10): about 0.45 USD for an article of 2,000 words. The worst case is about 20 USD a day, with the dev limit of 50 links, which the maintainer decided to keep. The budget alerts of [setup.md](setup.md#step-1-budget-with-alerts) stay the second safety net.

Redeploy the steps, on the Mac, in your own terminal as in "Pipeline 5". The step services now get `FEED_BUCKET`, `FEED_PREFIX`, `TTS_VOICE` and `GOOGLE_CLOUD_PROJECT` and a request timeout of 600 seconds (a step stops itself at `STEP_TIMEOUT_SECONDS`, 540 in dev):

```bash
./pipeline-deploy.sh dev
```

The confirmation lists which of the steps run real code. Then send one real link and its brief from the Mac with `scripts/send-link.sh` ([digest-sender.md](digest-sender.md)), choosing a public article of at least 150 words:

```bash
scripts/send-link.sh "https://example.com/an-article" "A short brief"
```

Expected: `202` and the execution id. Within a few minutes:

- [ ] The pipeline bucket has, for the link id, `extraction/<link id>.txt`, `translation/<link id>.txt`, `audio/<link id>.mp3`, `mp3/<link id>.mp3`, `feed/<link id>.txt` and `outcome/<link id>.txt`, which says `processed`:

  ```bash
  gcloud storage ls "gs://$PIPELINE_BUCKET/dev/**"
  ```

- [ ] The feed bucket has `test/<link id>.mp3` (the value of `FEED_PREFIX`), and the episode is in the podcast app after the feed refreshes:

  ```bash
  gcloud storage ls "gs://$BUCKET_NAME/test/"
  ```

- [ ] The episode plays past the brief clip to the end, and seeking works in the podcast app. If it does not, note it on issue #134: the joined MP3 pieces may carry headers that confuse players.

- [ ] Pages the extraction refuses end the run as `failed extraction: <reason>`, a permanent error (`422`) with no retry: `too short: <n> words` under 150 words (a short login page too), `too long: <n> characters` over 60,000, `paywalled` for a paywall page, `robots.txt disallows` when the site's `robots.txt` forbids the fetch (a `robots.txt` that times out or answers `5xx` does not stop the fetch: the step logs a warning with the host and goes on), `no article text` for a page that is not HTML or has no text to extract, `page too large` for a download over the size limit and `download failed: <status>` for a client error. A `5xx` or timeout of the download is transient (`503`) and is retried; after the retries are used up, the run can also end as `failed extraction: download unavailable: <status>`.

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
gcloud secrets delete linkcast-api-secret-dev --quiet
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:linkcast-step@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/cloudtranslate.user
gcloud storage buckets remove-iam-policy-binding "gs://$BUCKET_NAME" --member="serviceAccount:linkcast-step@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectUser
gcloud services disable translate.googleapis.com texttospeech.googleapis.com
gcloud iam service-accounts delete "linkcast-entry@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
gcloud iam service-accounts delete "linkcast-workflow@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
gcloud iam service-accounts delete "linkcast-step@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
```

The Firestore documents of the collection `links` are deleted from the console.
