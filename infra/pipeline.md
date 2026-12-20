# Runbook: the pipeline (walking skeleton of #111)

This runbook creates what the walking skeleton of the core workflow needs in the GCP project, deploys the `dev` environment and checks it. Run the sections in order: the APIs, the bucket and the dataset, the accounts with every grant they need, the secret, the deploy, the grants that need the deployed services, then the checks. The design is in [docs/core-workflow.md](../docs/core-workflow.md). **The maintainer runs it by hand**, from a shell and, for the deploy, from Terminal.app on the Mac. Sessions never run any of it.

**Where the commands run.** In a shell logged in with `gcloud` as the owner of the project: Cloud Shell, or the owner's own terminal (one where `AGENT_ROLE` is empty). It needs the Google Cloud SDK with `gcloud` (its `gcloud storage` commands replace `gsutil`) and `bq`, plus `jq`, and the variables of `gcp.env` and `config/dev.env` loaded. Cloud Shell has all of these tools. The deploy scripts need the checkout and run in Terminal.app on the Mac.

It uses the variables of [setup.md](setup.md) and one more, `PIPELINE_BUCKET`: a globally unique bucket name you choose, added to your local `gcp.env` (see `gcp.example.env`). The names of the secrets and of the service accounts are variables of `config/<env>.env` (`API_SECRET_NAME`, `NOTION_TOKEN_SECRET`, `ENTRY_SA`, `WORKFLOW_SA`, `STEP_SA`, `DIGEST_SA`); the commands below use them, and the actual names are in that file. Three values are read from GCP into the shell and never written in a file: `ENTRY_URL`, `API_SECRET` and `EXECUTION`. Nothing real is written in this repository. In a new shell session:

```bash
cd linkcast
set -a; source gcp.env; source config/dev.env; set +a
gcloud config set project "$PROJECT_ID"
gcloud config set run/region "$REGION"
```

## Pipeline 1: Enable the APIs

```bash
gcloud services enable workflows.googleapis.com bigquery.googleapis.com secretmanager.googleapis.com \
  texttospeech.googleapis.com aiplatform.googleapis.com
```

Expected: `Operation "operations/..." finished successfully.` Cloud Run, Artifact Registry and Firestore are enabled by the runbook of #1. Text-to-Speech and Vertex AI (Gemini, the rewrite step) are for the real steps of `dev`; Text-to-Speech needs no IAM role. The deploy script enables Cloud Build for the run and disables it again.

## Pipeline 2: Bucket

```bash
gcloud storage buckets create "gs://$PIPELINE_BUCKET" \
  --location="$REGION" \
  --uniform-bucket-level-access \
  --public-access-prevention
```

Expected: a `Creating` line with your bucket name. The bucket is private. Its files are named `<environment>/<folder>/<link id>.txt`.

Its files are working files, so a lifecycle rule deletes each object 30 days after it was created. The maintainer set it by hand on 2026-12-08; on a new project set it the same way:

```bash
cat > "$HOME/lifecycle.json" <<'EOF'
{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 30}}]}
EOF
gcloud storage buckets update "gs://$PIPELINE_BUCKET" --lifecycle-file="$HOME/lifecycle.json"
```

The bucket also keeps the Soft Delete protection that Cloud Storage turns on for a new bucket (7 days unless changed): an object deleted by the rule or by hand can still be restored in that window, and is still billed during it. Check both:

```bash
gcloud storage buckets describe "gs://$PIPELINE_BUCKET" --format='yaml(lifecycle_config,soft_delete_policy)'
```

Expected: one `Delete` rule with `age: 30`, and the soft delete policy with its retention.

## Pipeline 3: BigQuery dataset and table

```bash
bq --location="$REGION" mk --dataset "${PROJECT_ID}:linkcast"
bq mk --table "${PROJECT_ID}:linkcast.step_runs" src/linkcast/pipeline/step_runs.schema.json
```

Expected: `Dataset ... successfully created` and `Table ... successfully created`.

## Pipeline 4: Service accounts and grants

Three accounts for each environment, no keys. The commands are for `dev`; for `prod`, first run the loading line with `config/prod.env` (`set -a; source gcp.env; source config/prod.env; set +a`), then the same commands with `prod` in place of `dev` everywhere:

```bash
gcloud iam service-accounts create "$ENTRY_SA" --display-name="LinkCast entry function (dev)"
gcloud iam service-accounts create "$WORKFLOW_SA" --display-name="LinkCast workflow (dev)"
gcloud iam service-accounts create "$STEP_SA" --display-name="LinkCast pipeline steps (dev)"
```

The grants, and nothing else:

```bash
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/workflows.invoker" --condition=None
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/datastore.user" --condition=None
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/datastore.user" --condition=None
gcloud storage buckets add-iam-policy-binding "gs://$PIPELINE_BUCKET" \
  --member="serviceAccount:${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/storage.objectUser" \
  --condition="title=linkcast-dev-folder,expression=resource.name.startsWith('projects/_/buckets/$PIPELINE_BUCKET/objects/dev/')"
gcloud storage buckets add-iam-policy-binding "gs://$PIPELINE_BUCKET" \
  --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/storage.objectUser" \
  --condition="title=linkcast-dev-folder,expression=resource.name.startsWith('projects/_/buckets/$PIPELINE_BUCKET/objects/dev/')"
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET_NAME" \
  --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/storage.objectUser" \
  --condition="title=linkcast-dev-folder,expression=resource.name.startsWith('projects/_/buckets/$BUCKET_NAME/objects/dev/')"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/aiplatform.user" --condition=None
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/datastore.viewer" --condition=None
```

Expected: the updated policies list each binding, the storage ones with their condition. The entry needs `roles/datastore.user` for the daily counter of #14 (`daily_limits/<environment>-<YYYY-MM-DD>` in Firestore) and, for the MCP route of #200, the records of `digest_links` in the same database (no new role). `$BUCKET_NAME` is the feed bucket of `gcp.env`: its last storage grant lets the feed step write the episode and its transcript under `dev/` of the feed bucket, without listing it; `pipeline-deploy.sh` reads the name as data and passes it to the steps as `FEED_BUCKET`. `roles/aiplatform.user` lets the rewrite step call Gemini, and the read-only `roles/datastore.viewer` lets it read the document `settings/<env>` with the model name, never write. Separately, a check and not a change: in the Billing page of the console, see that Vertex AI is covered by the existing budget and its alerts.

What the storage condition allows: reading, writing and deleting the objects under `dev/`, nothing else. It gives no listing of the bucket (Cloud Storage checks `storage.objects.list` on the bucket, which the expression does not match): the steps and the workflow never list, and the check that a file `exists()` is a read of that object.

Firestore and BigQuery permissions are **not** limited per environment: the accounts of `dev` can read and write the documents and the rows of `prod`, which are told apart only by the `environment` field and the counter prefix. Limiting them needs a separate database or dataset.

The `bq` CLI cannot set dataset permissions in this project (it fails with "This feature requires allowlisting"), so grant the role on the dataset `linkcast` in the Google Cloud console:

1. Open BigQuery, then Explorer, expand the project and select the dataset `linkcast`.
2. Click Sharing, then Permissions, then Add principal.
3. Principal: the address of the workflow account, which `echo "${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com"` prints (for your terminal only, never for GitHub).
4. Role: BigQuery Data Editor.
5. Click Save.

Check:

```bash
bq show --format=prettyjson "${PROJECT_ID}:linkcast"
```

Expected: an entry in `access` for the workflow account with role `WRITER` (or `roles/bigquery.dataEditor`).

In `prod`, where the steps are mocks, the last three grants (the feed bucket and the two Gemini roles) are needed only when the rewrite step and the feed step stop being mocks there.

The role `roles/run.invoker` of the workflow account on each step service is granted in "Pipeline 7", after the first deploy creates the services.

### Cloud Translation (optional removal)

The pipeline no longer uses Cloud Translation: the rewrite step replaced it (#177). A project that still has the old service, its grant or the API can remove them, once, after the loading line; leaving them costs nothing but clutter:

```bash
gcloud run services delete linkcast-step-translation-dev --region="$REGION" --quiet
gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/cloudtranslate.user" --condition=None
gcloud services disable translate.googleapis.com
```

Expected: the service deleted, the project policy without the Cloud Translation binding for the step account, the API disabled. The old files `translation/<link id>.txt` in the pipeline bucket stay until you reset the environment (`work`, [ctl.md](ctl.md)).

## Pipeline 5: The API secret (#3)

The entry is public and checks a token itself (D19). One secret per environment, named by `API_SECRET_NAME` in `config/<env>.env`, in Secret Manager. Generate it in the shell without printing it, and do this before the deploy, which reads it (the API is enabled in "Pipeline 1"):

```bash
openssl rand -base64 32 | tr -d '\n' | gcloud secrets create "$API_SECRET_NAME" --data-file=- --replication-policy=automatic
gcloud secrets add-iam-policy-binding "$API_SECRET_NAME" \
  --member="serviceAccount:${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

For `prod`, first run the loading line with `config/prod.env` (`set -a; source gcp.env; source config/prod.env; set +a`), then the same commands with `prod` in place of `dev` in the names. Expected: `Created version [1] of the secret` and the updated policy of the secret. The role is granted on the secret, never on the project, so the entry of an environment reads only its own secret. The secret only lets a caller add links: the entry has no route that reads, lists or deletes anything. Its value is never written in the repository and never printed; the script of #131 reads it into a local file.

## Pipeline 6: Deploy the environment

On the Mac, in your own terminal, logged in with `gcloud`, from the checkout with `gcp.env` and `config/dev.env` loaded (`gcp.env` must hold `PIPELINE_BUCKET` and `BUCKET_NAME`). The script never logs in or out:

```bash
./pipeline-deploy.sh dev
```

To deploy only some parts, name them after the environment: `workflow`, `entry`, `digest-reader` or `step:<name>` (one of `extraction`, `rewrite`, `audio`, `mp3`, `feed`), for example `./pipeline-deploy.sh dev workflow step:mp3`. An unknown part is refused before anything runs. Cloud Build is enabled only when a step image is built or the entry function is deployed (its deploy from source uses it). The rest of this section describes a run with no part, which deploys everything but the digest reader: that part is deployed only when named, only to `dev` for now, after the steps of [digest-reader.md](digest-reader.md).

With the steps of "Pipeline 1" to "Pipeline 5" done, the first deploy of `dev` runs its real steps (`MOCK_STEPS` is empty in `config/dev.env`; `prod` keeps the mocks). The step services get `FEED_BUCKET`, `TTS_VOICE` and `GOOGLE_CLOUD_PROJECT` and a request timeout of 600 seconds (a step stops itself at `STEP_TIMEOUT_SECONDS`, 540 in `dev`). The script takes the latest `main`, asks you to type `deploy`, builds the one step image (shared by the five steps; the variable `STEP` chooses the module at deploy time) with Cloud Build, deploys the five step services (`linkcast-step-<step>-dev`) with the limits of `config/dev.env`, the workflow `linkcast-episode-dev` and the function `linkcast-entry-dev`, then disables Cloud Build again and deletes the buckets that Google creates along the way: the Cloud Build source buckets and the regional logs bucket (named with the project number) after a run that built an image, and the bucket `run-sources-<project id>-<region>` of the function's uploaded source after a run that deployed the function. The deploy of the function from source also creates an Artifact Registry repository `cloud-run-source-deploy`, which the script leaves in place (the teardown removes it). If the cleanup fails, finish it as in "Updating the service" of [setup.md](setup.md#updating-the-service).

## Pipeline 7: Let the workflow call the steps

After the first deploy, once. The commands are for `dev`; for `prod`, load `config/prod.env` as in "Pipeline 4" and use `prod` in place of `dev`, here and in "Pipeline 6":

```bash
for step in extraction rewrite audio mp3 feed; do
  gcloud run services add-iam-policy-binding "linkcast-step-$step-dev" \
    --region="$REGION" \
    --member="serviceAccount:${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
    --role="roles/run.invoker"
done
```

Expected: the updated policy of each service. Nobody else can call the steps. The only services open to `allUsers` are `linkcast-entry-<env>` and `linkcast-feed-<env>`.

The entry is the one public service of the pipeline. `pipeline-deploy.sh` deploys it with `--allow-unauthenticated`; check that the invoker `allUsers` is on it, and add it if an organisation policy stopped the deploy from doing so:

```bash
gcloud run services add-iam-policy-binding linkcast-entry-dev \
  --region="$REGION" --member="allUsers" --role="roles/run.invoker"
```

Expected: the updated policy with `allUsers` as `roles/run.invoker`. Without the token the function answers `401`, so a public address alone starts nothing.

## Pipeline 8: Checks of the real steps

`dev` runs the five real steps: the extraction downloads the page and takes its text and its blocks, the rewrite step (#177, #191) has Gemini on Vertex AI write the spoken text in Italian, the audio and mp3 steps use Cloud Text-to-Speech, and the feed step copies the episode into the feed bucket of [setup.md](setup.md) as `<environment>/<link id>.mp3`, with its transcript `<environment>/<link id>.vtt` (#182, #188), which the feed service of that environment lists. The model of the rewrite step is the setting `rewrite_model` (default `REWRITE_MODEL` of `config/<env>.env`, on the `global` location). The cost estimate is in [docs/core-workflow.md](../docs/core-workflow.md); the budget alerts of [setup.md](setup.md#step-1-budget-with-alerts) stay the second safety net behind the daily limit.

Send one real link and its brief from the Mac with `scripts/send-link.sh` ([digest-sender.md](digest-sender.md)), choosing a public article of at least 150 words:

```bash
scripts/send-link.sh "https://example.com/an-article" "A short brief"
```

Expected: `202` and the execution id. Within a few minutes:

- [ ] The pipeline bucket has, for the link id, `extraction/<link id>.txt`, `extraction/<link id>.blocks.json`, `rewrite/<link id>.txt` (request line, Italian title, brief, body), `rewrite/<link id>.sections.json`, `audio/<link id>.mp3`, `mp3/<link id>.mp3`, `feed/<link id>.txt` and `outcome/<link id>.txt`, which says `processed`, and no `translation/` file:

  ```bash
  gcloud storage ls "gs://$PIPELINE_BUCKET/dev/**"
  ```

- [ ] The feed bucket has `dev/<link id>.mp3` and, next to it, the transcript `dev/<link id>.vtt`, and the episode is in the podcast app after the feed refreshes:

  ```bash
  gcloud storage ls "gs://$BUCKET_NAME/dev/"
  ```

- [ ] In the podcast app the episode plays past the brief clip to the end, and seeking works. If it does not, note it on issue #134: the joined MP3 pieces may carry headers that confuse players. Castamatic shows the transcript of the private feed: it is the same text as the audio, the Italian title, the brief and then the body, in order.
- [ ] The Firestore document of the link has `status` `processed` and `metadata` with the numbers of the rewrite step, listed in "Pipeline 10".
- [ ] The episode reads like a text written for the ear, in Italian, with the title in Italian (the feed still shows the original title).
- [ ] Pages the extraction refuses end the run as `failed extraction: <reason>`, a permanent error (`422`) with no retry: `too short: <n> words` under 150 words (a short login page too), `too long: <n> characters` over 60,000, `paywalled` for a paywall page, `robots.txt disallows` when the site's `robots.txt` forbids the fetch (a `robots.txt` that times out or answers `5xx` does not stop the fetch: the step logs a warning with the host and goes on), `no article text` for a page that is not HTML or has no text to extract, `page too large` for a download over the size limit and `download failed: <status>` for a client error. A `5xx` or timeout of the download is transient (`503`) and is retried; after the retries are used up, the run can also end as `failed extraction: download unavailable: <status>`.
- [ ] A rewrite failure shows as `failed rewrite: <reason>` with no article text: `rewrite blocked: RECITATION` (or `SAFETY`) is permanent (`422`, no fallback); an empty, truncated or unreadable answer, `429`, `5xx` and timeouts are `503` and are retried. `rewrite failed: HTTP 403` or `404` means the role or the model id is wrong: check "Pipeline 4" and `./linkcast-ctl.sh settings show --env dev`.
- [ ] The model changes with no deploy: `./linkcast-ctl.sh settings set rewrite_model <model id> --env dev` ([ctl.md](ctl.md)).

## Pipeline 9: Checks with mock steps

These checks apply only to a deployment whose steps are all in `MOCK_STEPS`: today `prod`, deployed with `./pipeline-deploy.sh prod` after "Pipeline 1" to "Pipeline 7" done for `prod`. The short example page, the mock lines in the `feed/` file and `mock_fail` only work with mock code; a mock run publishes no transcript. The real run of `dev` is checked in "Pipeline 8". The commands below are for `prod`: load its variables first (`set -a; source gcp.env; source config/prod.env; set +a`).

Read the address of the entry and send a link:

```bash
ENTRY_URL=$(gcloud run services describe linkcast-entry-prod --region="$REGION" --format='value(status.url)')
API_SECRET=$(gcloud secrets versions access latest --secret="$API_SECRET_NAME")
curl -s -X POST -H "Authorization: Bearer $API_SECRET" -H "Content-Type: application/json" -d '{"url":"https://example.com/skeleton","brief":"Skeleton test"}' "$ENTRY_URL/links"
```

The secret stays in the shell variable: do not echo it, and close the shell session when you have finished.

Expected: `{"execution":"<execution id>"}` with status `202`. Set `EXECUTION` to that id, then:

```bash
bq query --use_legacy_sql=false "SELECT time, link_id, step, event, attempt, output FROM linkcast.step_runs WHERE execution = '$EXECUTION' ORDER BY time"
gcloud storage ls "gs://$PIPELINE_BUCKET/prod/**"
```

Checks of the skeleton:

- [ ] There are seven files with the link id, one in each of `request/`, `extraction/`, `rewrite/`, `audio/`, `mp3/`, `feed/` and `outcome/`. The `feed/` file has six lines, the request line and one per step, in order, and the `outcome/` file says `processed`.
- [ ] The tracking rows are `register` `done`, then `started` and `done` for each of the steps called (five), then `finish` `processed`.
- [ ] In the console, the Firestore document of the link has `status` `processed` and `stage` `feed`.
- [ ] A link with `mock_reject` in its URL has only the `request/` and `outcome/` files, and no step rows. Its rows are `register` `rejected` and `finish` `rejected`, and its `status` is `rejected`.
- [ ] A link with `?mock_fail=rewrite:permanent` in its URL has files up to `extraction/`, plus `outcome/`, which says it failed at `rewrite`. It has a `failed` row for `rewrite`, and its `status` is `failed`.
- [ ] Each step service has the limits of `config/prod.env`: maximum instances 1, for the revision and for the service, and concurrency 1. Expected for each of the five: `1`, `1` and `1`:

  ```bash
  for step in extraction rewrite audio mp3 feed; do
    gcloud run services describe "linkcast-step-$step-prod" --region="$REGION" --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale",metadata.annotations."run.googleapis.com/maxScale",spec.template.spec.containerConcurrency)'
  done
  ```

- [ ] The daily limit: the entry accepts `DAILY_EPISODE_LIMIT` links per calendar day in Rome (`20` in `config/prod.env`), counting the ones already sent today, and answers `429` with `{"error":"daily limit of 20 links reached"}` to the next, with no new execution. Send links until the first `429`:

  ```bash
  for n in $(seq 1 21); do curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $API_SECRET" -H "Content-Type: application/json" -d '{"url":"https://example.com/limit","brief":"Limit test"}' "$ENTRY_URL/links"; done
  ```

  Expected: `202` lines, then `429` from the twenty-first link of the day on. In the console, the Firestore document `daily_limits/prod-<today>` has `count` `20`. The counter restarts the next day; to clear it earlier, run `./linkcast-ctl.sh reset limits --env prod` ([ctl.md](ctl.md)).
- [ ] The entry runs one request at a time on one instance:

  ```bash
  gcloud run services describe linkcast-entry-prod --region="$REGION" --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale",metadata.annotations."run.googleapis.com/maxScale",spec.template.spec.containerConcurrency)'
  ```

  Expected: `1`, `1` and `1`: the maximum of the revision, the maximum of the service and the concurrency.
- [ ] The token is required. A call with no `Authorization` header, and one with a wrong value, answer `401` with `{"error":"unauthorized"}`, start no execution and are not counted against the daily limit:

  ```bash
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Content-Type: application/json" -d '{"url":"https://example.com/token","brief":"No token"}' "$ENTRY_URL/links"
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer wrong" -H "Content-Type: application/json" -d '{"url":"https://example.com/token","brief":"Wrong token"}' "$ENTRY_URL/links"
  ```

  Expected: `401` twice. The `daily_limits/prod-<today>` counter does not change.
- [ ] Revocation. Add a new version of the secret, disable the old one, redeploy the entry, and check that the old value is rejected and the new one accepted:

  ```bash
  OLD_SECRET=$API_SECRET
  openssl rand -base64 32 | tr -d '\n' | gcloud secrets versions add "$API_SECRET_NAME" --data-file=-
  gcloud secrets versions disable 1 --secret="$API_SECRET_NAME"
  ./pipeline-deploy.sh prod entry
  API_SECRET=$(gcloud secrets versions access latest --secret="$API_SECRET_NAME")
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $OLD_SECRET" -H "Content-Type: application/json" -d '{"url":"https://example.com/token","brief":"Old token"}' "$ENTRY_URL/links"
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $API_SECRET" -H "Content-Type: application/json" -d '{"url":"https://example.com/token","brief":"New token"}' "$ENTRY_URL/links"
  ```

  Expected: `401`, then `202`. Run the deploy from Terminal.app on the Mac; `1` is the number of the version you disable. The entry reads the secret at start, so a redeploy is what makes it take the new version.
- [ ] The budget with alerts of step 1 of [setup.md](setup.md#step-1-budget-with-alerts) exists (V4): it is the second safety net behind the daily limit.
- [ ] Three links sent at once all end as `processed`. Some step rows may show a transient `failed` (`429`, step busy) followed by a `done`.
- [ ] A link with `?mock_fail=audio:transient` has, for `audio`, a `started` and a `failed` (transient) row for attempt 1, then `started` and `done` for attempt 2. The run ends as `processed`.

## Pipeline 10: The spoken text as a brief and a body (#191)

This section is for a `dev` that still runs the rewrite of #177 and is being moved to the version of #191; a new project skips steps 1 to 3 and starts at the test links.

Issue #191 changes what the episode says. The rewrite step writes the text with a chain of seven requests to Gemini: first the title and the context, then the approach, the implementations, the results, the limits and the open questions, which make the body, and last a brief of four short fields (who made it, what is new, how mature it is, the key result). The brief is spoken first, after the title, then the body. The brief sent with the link is no longer spoken: it goes into the episode notes, and without one the notes show the new brief. The abstract step of #159 is removed, so the workflow calls five steps. The design is in the issue #192. No new API and no new grant: the step uses the roles of "Pipeline 4". The step also saves `rewrite/<link id>.sections.json`, the answer to each request with its tokens, which you read to compare two versions of the prompts.

Run it in this order. Load the variables first, as in "Loading the variables" of [setup.md](setup.md), with `config/dev.env`.

**1. Check that `dev` runs the rewrite of #177.** The Firestore document of a recent episode (console, collection `links`) must have `rewrite_chunks` in its `metadata`. If it does not, deploy the current `main` first (`./pipeline-deploy.sh dev`), before you merge the pull request of #191.

**2. Baseline, before the deploy.** Send the five test links while `dev` still runs the rewrite of #177: they are "today's episodes" for the comparison, and after the deploy they can no longer be made. Always without a brief, with the command at the end of this section. Wait until the five episodes are in the feed (the podcast app after a refresh, or `gcloud storage ls "gs://$BUCKET_NAME/dev/"`).

**3. Deploy**, with no run in progress, because the shape of `rewrite/<link id>.txt` changes. In your own terminal on the Mac, in one command (the steps and the workflow must change together):

```bash
./pipeline-deploy.sh dev step:rewrite step:audio step:mp3 step:feed workflow
```

Expected: the four services and the workflow deployed. No new grant is needed: the workflow account already calls these services.

**4. Second round.** Send the same five links again with the same command. Each run has its own link id, so the episodes of the baseline stay in the feed; the titles may be the same, so tell the two rounds apart by publication date. Each round counts as 5 episodes of the daily limit of `dev`, which is 50.

**5. Comparison.** Listen to the two rounds in Castamatic, which shows the transcript of the private feed. The old episodes have no saved sections, so between the two rounds the comparison is by ear. Then read the saved answers and the numbers of the second round:

```bash
gcloud storage cat "gs://$PIPELINE_BUCKET/dev/rewrite/<link id>.sections.json"
```

and in the console the `metadata` of the link in Firestore: `rewrite_prompt_version`, `rewrite_article_words`, `rewrite_requests` (always 7), `rewrite_words` and `rewrite_over_ceiling` (more than 1,000 words), `rewrite_words_<field>` for the ten fields (0 means absent), `rewrite_marks` (the characters that the punctuation rule forbids, only counted), and `rewrite_tokens_in`, `rewrite_tokens_cached`, `rewrite_tokens_out`. A `rewrite_tokens_cached` of 0 on a long article means the automatic cache of the model is not working; below about 6,000 tokens it is expected. After a later change of the prompts, send the five links once more and compare the saved answers and the numbers first, then by ear.

Checks:

- [ ] The five links of the second round end as `processed`, with five tracking steps each.
- [ ] The episode opens with the Italian title and a brief of about 20 to 30 seconds, then the body; a field the article does not cover is simply not said; no figure or name in it is missing from the article.
- [ ] The episode is under about five minutes (`rewrite_words` under 1,000). The article of the test set that is only an abstract of a paper gives a short text with some empty fields.
- [ ] The transcript in Castamatic is the same text as the audio, with the brief and the body in order.
- [ ] A failure shows as `failed rewrite: <reason>` with no article text: `rewrite has no body` or `rewrite blocked: ...` is permanent (`422`); an unusable answer, `429`, `5xx`, or a timeout are `503` and are retried from the first request.

The command of both rounds, from the repository root. It sends to `dev`, without a brief, and prints one `202 execution=...` line per link:

```bash
for url in \
  "https://www.anthropic.com/research/migrating-api-to-rust" \
  "https://huggingface.co/blog/training-swarms" \
  "https://deepmind.google/blog/interpreting-mass-spectra-with-google-antigravity/" \
  "https://huggingface.co/blog/ggml-org/llamacpp-amd-bench" \
  "https://huggingface.co/papers/2611.28947"
do
  scripts/send-link.sh "$url"
done
```

**Optional, when you no longer need it:** the service of the removed abstract step stays in the project, unused. Delete it with:

```bash
gcloud run services delete linkcast-step-abstract-dev --region="$REGION" --quiet
```

Expected: the service deleted. Nothing calls it any more, and leaving it costs nothing but clutter. The old files `abstract/<link id>.txt` stay in the pipeline bucket until you reset the environment.

## Sending links from the digest

The daily digest sends its links to the entry with `scripts/send-link.sh`, which needs the API secret and the address of the entry on the Mac. [digest-sender.md](digest-sender.md) sets it up. Once the digest reader runs ([digest-reader.md](digest-reader.md)), the digest no longer uses the sender: the reader reads the Notion page in the cloud and starts the workflow directly. The entry has a second route, `POST /mcp` (#200), behind the same token check: the tool `send_links` of the digest connector, which takes at most `DIGEST_MAX_ITEMS` links per call (a variable of the entry, set by `pipeline-deploy.sh`) and counts them against the same daily limit. [digest-connector.md](digest-connector.md) sets it up and switches the digest over from the reader.

## Pipeline teardown

Only if you want to remove the skeleton. The lines are for `dev`; if `prod` was set up, first run the loading line with `config/prod.env` (`set -a; source gcp.env; source config/prod.env; set +a`), then run again the lines that name `dev`, with `prod` in place of `dev`, and the lines that use the secret and account variables (`$STEP_SA`, `$API_SECRET_NAME` and the other names), which now point to `prod`:

```bash
for step in extraction rewrite audio mp3 feed; do
  gcloud run services delete "linkcast-step-$step-dev" --region="$REGION" --quiet
done
gcloud run services delete linkcast-step-abstract-dev --region="$REGION" --quiet
gcloud run services delete linkcast-entry-dev --region="$REGION" --quiet
gcloud workflows delete linkcast-episode-dev --location="$REGION" --quiet
bq rm -r -f --dataset "${PROJECT_ID}:linkcast"
gcloud storage rm --recursive "gs://${PIPELINE_BUCKET:?}"
gcloud artifacts repositories delete cloud-run-source-deploy --location="$REGION" --quiet
gcloud secrets delete "$API_SECRET_NAME" --quiet
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/workflows.invoker --condition=None
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/datastore.user --condition=None
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/datastore.user --condition=None
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/aiplatform.user --condition=None
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/datastore.viewer --condition=None
gcloud storage buckets remove-iam-policy-binding "gs://$BUCKET_NAME" --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectUser --all
gcloud services disable texttospeech.googleapis.com aiplatform.googleapis.com
gcloud iam service-accounts delete "${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
gcloud iam service-accounts delete "${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
gcloud iam service-accounts delete "${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
```

The Firestore documents of the collection `links` are deleted from the console. If the project still has Cloud Translation, remove it with the note at the end of "Pipeline 4".
