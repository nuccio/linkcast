# Runbook: the pipeline

This runbook creates what the core workflow needs in the GCP project, deploys the `dev` environment and checks it. It is for `dev`: `prod` gets a project of its own ([terraform.md](terraform.md)). Run the sections in order: the APIs, the bucket and the dataset, the accounts with every grant they need, the secret, the deploy, the grants that need the deployed services, then the checks. The design is in [docs/core-workflow.md](../docs/core-workflow.md). **The maintainer runs it by hand**, from a shell and, for the deploy, from Terminal.app on the Mac. Sessions never run the runbook; worker sessions run `pipeline-deploy.sh` for `dev` only, in agents' mode, as [the workflow document](../docs/maintainer-agent-workflow.md#gcp-access-of-the-sessions) allows.

**Where the commands run.** In a shell logged in with `gcloud` as the owner of the project: Cloud Shell, or the owner's own terminal (one where `AGENT_ROLE` is empty). It needs the Google Cloud SDK with `gcloud` (its `gcloud storage` commands replace `gsutil`) and `bq`, plus `jq`, and the variables of `config/dev/gcp.env` and `config/dev/app.env` loaded. Cloud Shell has all of these tools. The deploy scripts need the checkout and run in Terminal.app on the Mac.

It uses the variables of [setup.md](setup.md) and one more, `PIPELINE_BUCKET`: a globally unique bucket name you choose, added to your local `config/dev/gcp.env` (see `config/dev/gcp.example.env`). The names of the secrets and of the service accounts are variables of `config/<env>/app.env` (`API_SECRET_NAME`, `ENTRY_SA`, `WORKFLOW_SA`, `STEP_SA`); the commands below use them, and the actual names are in that file. Three values are read from GCP into the shell and never written in a file: `ENTRY_URL`, `API_SECRET` and `EXECUTION`. Nothing real is written in this repository. In a new shell session:

```bash
cd linkcast
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
gcloud config set project "$PROJECT_ID"
gcloud config set run/region "$REGION"
```

## Pipeline 1: Enable the APIs

```bash
gcloud services enable workflows.googleapis.com bigquery.googleapis.com secretmanager.googleapis.com \
  texttospeech.googleapis.com aiplatform.googleapis.com
```

Expected: `Operation "operations/..." finished successfully.` Cloud Run, Artifact Registry and Firestore are enabled by the runbook of #1. Text-to-Speech and Vertex AI (Gemini, the rewrite step) are for the real steps of `dev`; Text-to-Speech, already enabled by step 10 of [setup.md](setup.md) for the welcome episode, needs no IAM role. The deploy script enables Cloud Build when it is not enabled and leaves it enabled (agents' mode never touches the APIs).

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

Three accounts for each environment, no keys. The commands are for `dev`. For `prod`, Terraform creates the accounts and these grants ([terraform.md](terraform.md)): run nothing here.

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

Expected: the updated policies list each binding, the storage ones with their condition. The entry needs `roles/datastore.user` for the users, the links and the daily counter of each user (`daily_limits/<user id>-<YYYY-MM-DD>` in Firestore) and, for the MCP route of #200, the records of `digest_links` in the same database (no new role). `$BUCKET_NAME` is the feed bucket of `gcp.env`: its last storage grant lets the feed step write the episode and its transcript under `dev/` of the feed bucket, without listing it; `pipeline-deploy.sh` reads the name as data and passes it to the steps as `FEED_BUCKET`. `roles/aiplatform.user` lets the rewrite step call Gemini, and the read-only `roles/datastore.viewer` lets it read the document `settings/<env>` with the model name, the field `user` of the link and that user's texts in `section_texts`, never write. Separately, a check and not a change: in the Billing page of the console, see that Vertex AI is covered by the existing budget and its alerts.

What the storage condition allows: reading, writing and deleting the objects under `dev/`, nothing else. It gives no listing of the bucket (Cloud Storage checks `storage.objects.list` on the bucket, which the expression does not match): the steps and the workflow never list, and the check that a file `exists()` is a read of that object.

Firestore and BigQuery permissions are **not** limited within a project. `dev` and `prod` are kept apart by their projects.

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

The role `roles/run.invoker` of the workflow account on each step service is granted in "Pipeline 7", after the first deploy creates the services.

### Removed steps (optional removal)

The pipeline no longer uses Cloud Translation: the rewrite step replaced it (#177). A project that still has the old service, its grant or the API can remove them, once, after the loading line; leaving them costs nothing but clutter:

```bash
gcloud run services delete linkcast-step-translation-dev --region="$REGION" --quiet
gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/cloudtranslate.user" --condition=None
gcloud services disable translate.googleapis.com
```

Expected: the service deleted, the project policy without the Cloud Translation binding for the step account, the API disabled. The old files `translation/<link id>.txt` in the pipeline bucket stay until you reset the environment (`work`, [ctl.md](ctl.md)).

The service of the removed abstract step may be in the project too, unused:

```bash
gcloud run services delete linkcast-step-abstract-dev --region="$REGION" --quiet
```

Expected: the service deleted. The old files `abstract/<link id>.txt` also stay until that reset.

## Pipeline 5: The API secret (#3)

The entry is public and checks the token of the user by its hash in Firestore ([users.md](users.md)): it reads no secret. The secret `API_SECRET_NAME`, one per environment, holds the maintainer's sending service token, which no service reads: the local file of `send-link.sh` holds its value ([digest-sender.md](digest-sender.md)). Create it empty: `./linkcast-ctl.sh user add --service-tokens` writes its first version (the API is enabled in "Pipeline 1"):

```bash
gcloud secrets create "$API_SECRET_NAME" --replication-policy=automatic
```

Expected: `Created secret [...]`. The secret only lets a caller add and retry links of the maintainer. Its value is never written in the repository and never printed. For `prod`, Terraform creates the secret: run nothing here.

## Pipeline 6: Deploy the environment

On the Mac, in your own terminal, logged in with `gcloud`, from the checkout. `config/dev/gcp.env` must hold `PIPELINE_BUCKET` and `BUCKET_NAME`. The script never logs in or out:

```bash
./pipeline-deploy.sh --env dev
```

For `prod`, follow [prod-deploy.md](prod-deploy.md), which gives the order. To deploy only some parts, name them after the environment: `workflow`, `entry`, `ui-api`, `ui` or `step:<name>` (one of `extraction`, `rewrite`, `audio`, `mp3`, `feed`), for example `./pipeline-deploy.sh --env dev workflow step:mp3`. An unknown part is refused before anything runs. Cloud Build is enabled only when an image is built: of the steps, of the entry or of the web page. The rest of this section describes a run with no part, which deploys everything but the web page: its parts are deployed only when named, after the steps of [ui.md](ui.md) (for `prod`, [prod-deploy.md](prod-deploy.md)).

With the steps of "Pipeline 1" to "Pipeline 5" done, the first deploy of `dev` runs its real steps (`MOCK_STEPS` is empty in `config/dev/app.env` and `config/prod/app.env`). The step services get `FEED_BUCKET`, `TTS_VOICE` and `GOOGLE_CLOUD_PROJECT` and a request timeout of 600 seconds (a step stops itself at `STEP_TIMEOUT_SECONDS`, 540 in `dev`). The script takes the latest `main`, asks you to type `deploy` (a wrong word asks again; Enter cancels), builds the one step image (shared by the five steps; the variable `STEP` chooses the module at deploy time) and the image of the entry with Cloud Build, deploys the five step services (`linkcast-step-<step>-dev`) with the limits of `config/dev/app.env`, the workflow `linkcast-episode-dev` and the function `linkcast-entry-dev` (the workflow and the function get the commit as the label `commit`; the function has no automatic base image updates, and the script reads that back), then deletes the buckets that Google creates along the way: the Cloud Build source buckets and the regional logs bucket (named with the project number) after a run that built an image. A project that deployed the entry from source may still have the bucket and the repository of that deploy ([agents-access.md](agents-access.md#leftovers-of-the-source-deploy)). In agents' mode the script asks for no `deploy`, runs only for `dev` from a clean checkout at `origin/main` (or, with `--branch <name>`, at the pushed commit of a reviewed branch: [Deploying a branch](agents-access.md#deploying-a-branch)), refuses unless `gcloud` impersonates `AGENT_SA`, builds as `AGENT_SA` with source and logs under `dev/build/` of `PIPELINE_BUCKET`, sets no invoker policy (so it updates only services that exist, except `ui-api` and `ui`, whose first deploy creates them, private). If the cleanup fails, finish it as in "Updating the service" of [setup.md](setup.md#updating-the-service).

## Pipeline 7: Let the workflow call the steps

After the first deploy, once. The commands are for `dev`; for `prod` the script sets the grants itself ([prod-deploy.md](prod-deploy.md)):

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

Expected: the updated policy with `allUsers` as `roles/run.invoker`. Without the token of an active user the function answers `401`, so a public address alone starts nothing.

## Pipeline 8: Checks of the real steps

`dev` runs the five real steps: the extraction downloads the page and takes its text and its blocks, the rewrite step (#177, #191) has Gemini on Vertex AI write the spoken text in Italian, with the texts the user of the link changed (#305), the audio and mp3 steps use Cloud Text-to-Speech, and the feed step copies the episode into the feed bucket of [setup.md](setup.md) as `<environment>/<link id>.mp3`, with its transcript `<environment>/<link id>.vtt` (#182, #188), which the feed service of that environment lists. The model of the rewrite step is the setting `rewrite_model` (default `REWRITE_MODEL` of `config/<env>/app.env`, on the `global` location). The cost estimate is in [docs/core-workflow.md](../docs/core-workflow.md); the budget alerts of [setup.md](setup.md#step-1-budget-with-alerts) stay the second safety net behind the daily limit.

Send one real link and its brief from the Mac with `scripts/send-link.sh` ([digest-sender.md](digest-sender.md)), choosing a public article of at least 150 words:

```bash
scripts/send-link.sh --env dev "https://example.com/an-article" "A short brief"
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

- [ ] In the podcast app the episode starts with the opening sound, then the title and the brief, with a clear pause around each and before the end. It plays to the end with no click at the joins, and seeking works. If it does not, note it on the issue: the joined MP3 pieces may carry headers that confuse players. Castamatic shows the transcript of the private feed: it is the same text as the audio, the Italian title, the brief and then the body, in order.
- [ ] The Firestore document of the link has `status` `processed` and `metadata` with the sizes `article_bytes`, `rewrite_bytes` and `mp3_bytes` (#335), and with the numbers of the rewrite step: `rewrite_prompt_version`, `rewrite_article_words`, `rewrite_requests` (7, or 2 for an article with up to 760 words of prose), `rewrite_words` and `rewrite_over_ceiling` (more than 1,300 words), `rewrite_words_<field>` for the ten fields (0 means absent; the six of the body are always 0 with 2 requests), `rewrite_marks` (the characters that the punctuation rule forbids, only counted), `rewrite_addresses_removed` (the URLs and e-mail addresses taken out of the model's text, normally 0), `rewrite_sections_customized` (the parts the user changed, 0 by default; with 2 requests only the title and the opening count), and `rewrite_tokens_in`, `rewrite_tokens_cached`, `rewrite_tokens_out`. A `rewrite_tokens_cached` of 0 on a long article means the automatic cache of the model is not working; below about 6,000 tokens it is expected.
- [ ] The episode reads like a text written for the ear, in Italian, with the title in Italian (the feed still shows the original title).
- [ ] After the opening sound come the Italian title and a brief of about 20 to 30 seconds, then the body. A field the article does not cover is not said, and no figure or name in the episode is missing from the article.
- [ ] The episode is at most about six minutes at 1.25x (`rewrite_words` up to 1,300).
- [ ] Pages the extraction refuses end the run as `failed extraction: <reason>`, a permanent error (`422`) with no retry: `too short: <n> words` under 150 words (a short login page too), `too long: <n> characters` over 60,000, `paywalled` for a paywall page, `robots.txt disallows` when the site's `robots.txt` forbids the fetch (a `robots.txt` that times out or answers `5xx` does not stop the fetch: the step logs a warning with the host and goes on), `no article text` for a page that is not HTML or has no text to extract, `page too large` for a download over the size limit and `download failed: <status>` for a client error. A `5xx` or timeout of the download is transient (`503`) and is retried; after the retries are used up, the run can also end as `failed extraction: download unavailable: <status>`.
- [ ] A rewrite failure shows as `failed rewrite: <reason>` with no article text: `rewrite has no body` and `rewrite blocked: RECITATION` (or `SAFETY`) are permanent (`422`, no fallback); an empty, truncated or unreadable answer, `429`, `5xx` and timeouts are `503` and are retried from the first request. `rewrite failed: HTTP 403` or `404` means the role or the model id is wrong: check "Pipeline 4" and `./linkcast-ctl.sh settings show --env dev`.
- [ ] The model changes with no deploy: `./linkcast-ctl.sh settings set rewrite_model <model id> --env dev` ([ctl.md](ctl.md)).

## Sending links from the digest

`scripts/send-link.sh` sends a link to the entry by hand; it needs your sending service token and the address of the entry on the Mac. [digest-sender.md](digest-sender.md) sets it up. The entry has a second route, `POST /mcp` (#200), behind the same token check: the tool `send_links` of the digest connector, which takes at most `DIGEST_MAX_ITEMS` links per call (a variable of the entry, set by `pipeline-deploy.sh`) and counts them against the same daily limit of the user. [digest-connector.md](digest-connector.md) sets it up and switches the digest task over to it.

## Pipeline teardown

Only if you want to remove the pipeline. The lines are for `dev`; for `prod`, see "Going back" in [terraform.md](terraform.md):

```bash
for step in extraction rewrite audio mp3 feed; do
  gcloud run services delete "linkcast-step-$step-dev" --region="$REGION" --quiet
done
gcloud run services delete linkcast-step-abstract-dev --region="$REGION" --quiet
gcloud run services delete linkcast-entry-dev --region="$REGION" --quiet
gcloud workflows delete linkcast-episode-dev --location="$REGION" --quiet
bq rm -r -f --dataset "${PROJECT_ID}:linkcast"
gcloud storage rm --recursive "gs://${PIPELINE_BUCKET:?}"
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

The Firestore documents of the collection `links` are deleted from the console. The images are in the repository `linkcast` of [setup.md](setup.md). For what a deploy from source left, see [agents-access.md](agents-access.md#leftovers-of-the-source-deploy). If the project still has Cloud Translation, remove it as in "Removed steps" of "Pipeline 4".
