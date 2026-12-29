# Runbook: GCP project and Castamatic test

This runbook sets up the LinkCast infrastructure of issue #1 and proves that the privacy model (feed token in the address, private bucket) works in Castamatic. **The maintainer runs it by hand**, from the Google Cloud console and from a shell. Sessions never run any of it.

**Where the commands run.** In a shell logged in with `gcloud` as the owner of the project: Cloud Shell, or the owner's own terminal (one where `AGENT_ROLE` is empty). It needs the Google Cloud SDK with `gcloud` (its `gcloud storage` commands replace `gsutil`) and `bq`, plus `jq`, and the variables of `config/dev/gcp.env` and `config/dev/app.env` loaded (see "Loading the variables"); step 9 also uses Docker. Cloud Shell has all of these tools.

![Architecture of #1](../docs/diagrams/issue-1-architecture.svg)

Terraform creates the foundations of the project ([terraform-dev.md](terraform-dev.md)); this runbook does the rest. Every command uses shell variables, loaded from a local file and from the tracked configuration of the environment. Read the whole runbook before starting. Do the steps in order: the Logging exclusion (step 3) must exist before the service is deployed (step 10), so that no request carrying the token is ever logged.

## Variables

Nothing real is written in this repository, which is public. Every command uses shell variables, which come from two kinds of file (see "Loading the variables"), so commands can be pasted unchanged. Never paste a real value on GitHub.

| File | Tracked | Holds |
|---|---|---|
| `config/dev/app.env`, `config/prod/app.env` | yes | The parameters of an environment and the names of its secrets and service accounts: `FEED_TOKEN_SECRET`, `API_SECRET_NAME`, `FEED_SA`, `STEP_SA`, `WORKFLOW_SA`, `ENTRY_SA`. The service accounts are short names: the address is `<name>@<project id>.iam.gserviceaccount.com`. |
| `config/dev/gcp.env` | no, ignored by git | The real values of the project of `dev` |
| `config/dev/gcp.example.env`, `config/prod/gcp.example.env` | yes | The templates of the two `gcp.env`, with placeholders |
| `config/prod/gcp.env` | no, ignored by git | The real values of the project of `prod` ([terraform.md](terraform.md)) |

The variables of `config/dev/gcp.env`:

| Variable | Meaning |
|---|---|
| `PROJECT_ID` | The id of the existing GCP project named LinkCast |
| `REGION` | The region of every regional resource (`europe-west1`) |
| `BUCKET_NAME` | A globally unique bucket name you choose (used in step 5) |
| `PIPELINE_BUCKET` | The bucket of the pipeline, see [pipeline.md](pipeline.md) |
| `BILLING_ACCOUNT` | The billing account of the project, for the budget: only Terraform reads it ([terraform-dev.md](terraform-dev.md)) |
| `TEST_USER` | The address of the test user of [`linkcast-ctl verify`](ctl.md#verifying-dev): it belongs to nobody, for example one at `example.com`. Add it only once that command is on `main` |
| `UI_DOMAIN`, `FEED_DOMAIN`, `ENTRY_DOMAIN` | Optional, in both environments: the [custom domains](ui.md#custom-domains-the-maintainer) of the page, the feed and the entry |

Two more values are read from GCP into the shell and are never written in a file: `FEED_TOKEN` and `SERVICE_URL` (both in step 10). The image of step 9 has no variable: its address is `${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast:v1`.

### Loading the variables

A runbook with `gcloud` commands starts a shell session with the same line, run from the repository root:

```bash
cd linkcast
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
```

It exports the variables of both files to the commands started from the shell. For the production environment the line is `set -a; source config/prod/gcp.env; source config/prod/app.env; set +a`. **Run the line again every time you change environment**, in the same session or in a new one: the names of the secrets and of the accounts come from the file of the environment, and the ones of the other environment stay in the shell otherwise. Our scripts need no line: each reads the files of the environment given with `--env`, and ignores these variables.

The only angle-bracket placeholders left are in prose, where a value is described in words (step 1: the project of the budget; step 9: the name `<project id>_cloudbuild` of the Cloud Build bucket; step 12: the full feed address). They are never in a command.

## Environments

Every deployed resource of an environment ends in `-dev` or `-prod`, and its files in the bucket are under `dev/` or `prod/`. The commands below set up `dev`. The foundations of both environments are created with Terraform ([terraform-dev.md](terraform-dev.md) for `dev`, [terraform.md](terraform.md) for `prod`). `prod` has a project of its own, and its services are deployed with [prod-deploy.md](prod-deploy.md). Do not run the commands of this runbook for `prod`.

## Choices of the design

- Region: `europe-west1` (Belgium) for every regional resource. The location of the bucket and of Firestore cannot be changed afterwards.
- Budget: **10 per month**, in the currency of the billing account, with alerts at 50%, 90% and 100% of actual spending and at 100% of forecast spending.
- One service account for the feed service of each environment, `FEED_SA` in `config/<env>/app.env`. It reads Firestore with the read-only `roles/datastore.viewer`: the users and the links (#260).
- Every user has a feed token of their own, stored as a hash in Firestore ([users.md](users.md)). The secret `FEED_TOKEN_SECRET` holds only the maintainer's service token, which the service does not read.
- Cloud Run: minimum 0 and maximum 1 instance, 512 MiB, 1 vCPU, CPU only during requests.
- Cloud Build is a fallback of step 9 for the first setup, used when Docker cannot push the image, and the build of every run of `gcp-deploy.sh` ("Updating the service"). Only the resources and IAM roles of the foundations ([terraform-dev.md](terraform-dev.md)), and those named here and in [agents-access.md](agents-access.md), are created, with one temporary exception: the bucket of Cloud Build, removed again within step 9 or within each run of the script by the maintainer. The Cloud Build API stays enabled once [agents-access.md](agents-access.md) has been run (its step 3). No service account key is ever created.

## Before you start

In the shell, clone `main`, make your local copy of the variables file, fill it in, load it and open the project:

```bash
git clone https://github.com/nuccio/linkcast.git && cd linkcast
cp config/dev/gcp.example.env config/dev/gcp.env
```

Edit `config/dev/gcp.env` with a text editor: set `PROJECT_ID` and `BUCKET_NAME` (and `REGION` if you chose another one), and the other values when a later runbook needs them. Keep every value in double quotes. Git ignores it, so the real values stay out of every commit; never commit it, force-add it or paste it anywhere. Then, with the line of "Loading the variables":

```bash
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
git check-ignore config/dev/gcp.env
gcloud config set project "$PROJECT_ID"
gcloud config set run/region "$REGION"
```

Expected: `git check-ignore` prints `config/dev/gcp.env` (it is ignored), then `Updated property [core/project].` and `Updated property [run/region].`

## Step 1: Budget with alerts

Terraform creates it ([terraform-dev.md](terraform-dev.md)): `LinkCast dev`, scoped to the project `<PROJECT_ID>`, with the four alerts above, sent to the billing account administrators. The budget only warns; it does not stop spending.

## Step 2: Enable the APIs

Terraform enables them ([terraform-dev.md](terraform-dev.md)): Cloud Run, Firestore, Secret Manager, Artifact Registry, Text-to-Speech, Vertex AI and the others of the foundations. Cloud Storage and Logging are already enabled.

## Step 3: Logging exclusion for the request log

Cloud Run's automatic request log records the full address, and so the token. Terraform creates the exclusion `linkcast-request-log`, for the request log of `linkcast-feed-<env>`, before the service exists ([terraform-dev.md](terraform-dev.md)).

Check, before the first deploy: in the console, Logging, Logs Router, the `_Default` sink lists the exclusion, enabled. The service's own one-line logs (route, status, size, user agent; never the path) are in a different log and are not excluded. If this step is missed and the service has already been used, the token is in the logs: delete it ([users.md](users.md), "A leaked token").

### Addresses sent to the web page

The bookmark and the iPhone shortcut of the web page ([ui.md](ui.md)) put the address of an article in the URL of a request. Terraform creates a second exclusion, `linkcast-ui-address`, for those requests of `linkcast-ui-<env>` ([terraform-dev.md](terraform-dev.md)). It must exist before the page that reads the address is deployed. The other requests of the page stay in the log.

Expected: both exclusions are listed on the `_Default` sink, enabled.

## Step 4: Service account

Terraform creates it ([terraform-dev.md](terraform-dev.md)): the account `FEED_SA`, whose address is `${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com`.

## Step 5: Bucket

Terraform creates the bucket and grants `FEED_SA` the role `roles/storage.objectViewer` on it, with a condition ([terraform-dev.md](terraform-dev.md)). The bucket is private.

What the condition allows, exactly. Cloud Storage checks `storage.objects.list` on the bucket, not on the objects, and a condition cannot limit a listing to a prefix. So the first half of the expression lets the account list **the whole bucket**: it can see the names and the metadata (size, dates, checksums) of every object, those under `prod/` too. The second half lets it read the **contents** of the objects under `dev/` only. It cannot read the contents of anything else, and it can write nothing. The service itself lists only its own folder.

## Step 6: Firestore

Terraform creates the `(default)` database, in Native mode, with delete protection ([terraform-dev.md](terraform-dev.md)). It starts empty. Each project has its own database; IAM does not limit it within the project.

The feed service reads the users and the links of Firestore, and never writes: Terraform grants `FEED_SA` the read-only `roles/datastore.viewer` on the project.

## Step 7: Secret of the maintainer's feed token

Terraform creates the secrets `FEED_TOKEN_SECRET` and `API_SECRET_NAME` empty, with automatic replication ([terraform-dev.md](terraform-dev.md)). The first version of the first one is written by `user add` in step 10. No account of the services reads them. **The replication policy of a secret cannot be changed after the secret is created.**

## Step 8: Upload the test episode and the cover

```bash
gcloud storage cp infra/test-episode.mp3 "gs://$BUCKET_NAME/dev/test-episode.mp3"
```

Expected: a `Copying file://infra/test-episode.mp3 to ...` line with the destination in your bucket, and a completion line.

Then upload the cover, from the checkout:

```bash
gcloud storage cp assets/cover-art/linkcast-cover-3000.png "gs://$BUCKET_NAME/dev/linkcast-cover-v1.png"
```

Expected: a `Copying file://assets/cover-art/linkcast-cover-3000.png to ...` line with the destination in your bucket, and a completion line. The name must be the one the feed uses: the setting `COVER_FILE`, which defaults to `linkcast-cover-v1.png`. The deploy command of step 10 does not set it, so the default applies.

## Step 9: Artifact Registry and image

Terraform creates the repository `linkcast` with a cleanup policy that keeps the last 2 images ([terraform-dev.md](terraform-dev.md)). Build and push the image with Docker in the shell (it uses your own login and adds no IAM):

```bash
gcloud auth configure-docker "${REGION}-docker.pkg.dev"
docker build -t "${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast:v1" .
docker push "${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast:v1"
```

Expected: the build ends with `Successfully tagged ...` and the push with a `digest: sha256:...` line.

### If the push fails

On 2026-11-28 the push ended with a connection refused error, while `curl` to the registry worked. If the same happens, build the image with Cloud Build instead. This is a temporary exception to "only the resources named here": it enables one extra API and creates one bucket, and you remove both at the end of this step. Run it from the checkout.

1. Note the APIs that are enabled now:

   ```bash
   gcloud services list --enabled --format='value(config.name)' | sort > ~/apis-before.txt
   ```

2. Build and push:

   ```bash
   gcloud builds submit --tag "${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast:v1" --region="$REGION" .
   ```

   It asks to enable the Cloud Build API: answering yes is your choice at run time. Right after the API is enabled a `PERMISSION_DENIED` can appear: wait a few minutes and retry. If it persists, stop. Do not grant roles to any account: that is an IAM change, which needs its own issue.

   The command creates a bucket named `<project id>_cloudbuild`, uploads the checkout to it (filtered by `.gitignore`, because the repository has no `.gcloudignore`, so the local `gcp.env` files are not uploaded) and runs the build as a Google-managed service account, not as an account of LinkCast.

3. Check that the image is there (the `v1` tag is listed):

   ```bash
   gcloud artifacts docker images list "${REGION}-docker.pkg.dev/$PROJECT_ID/linkcast" --include-tags
   ```

4. Remove what the fallback added:

   ```bash
   gcloud storage rm --recursive "gs://${PROJECT_ID:?}_cloudbuild"
   gcloud storage ls | grep _cloudbuild
   ```

   The Cloud Build API stays enabled ([agents-access.md](agents-access.md), step 3). The `grep` at the end should print nothing: if it prints a bucket (recent gcloud versions may name it `<project id>_<region>_cloudbuild`), delete that one too.

## Step 10: Deploy the service

```bash
gcloud run deploy linkcast-feed-dev \
  --image="${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast:v1" \
  --region="$REGION" \
  --service-account="${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --set-env-vars="AUDIO_BUCKET=$BUCKET_NAME,AUDIO_PREFIX=dev/,FEED_TITLE=LinkCast (dev)" \
  --min-instances=0 --max-instances=1 --max=1 \
  --memory=512Mi --cpu=1 --cpu-throttling \
  --allow-unauthenticated
```

Expected: `Service [linkcast-feed-dev] revision [linkcast-feed-dev-00001-...] has been deployed and is serving 100 percent of traffic.` and a line `Service URL: ...`. Public access (`roles/run.invoker` for `allUsers` on this service only) is needed because a podcast app cannot log in; the token of the user is the protection. If the command asks to enable an API or to create a repository, answer no and stop: it means a step above was missed.

**`--max-instances=1` and `--max=1` must be in the command.** Without them Cloud Run applies its own default maximum (the first setup ended up with 20), and the cost ceiling of the design is lost. `--max-instances` is the maximum of the revision; `--max` is the maximum of the service, which would apply if several revisions served traffic at once. Check both values of the live service; the expected output is `1` for each:

```bash
gcloud run services describe linkcast-feed-dev --region="$REGION" \
  --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale")'
gcloud run services describe linkcast-feed-dev --region="$REGION" \
  --format='value(metadata.annotations."run.googleapis.com/maxScale")'
```

If both print `1`, you are done. If one prints another value, run this fix:

```bash
gcloud run services update linkcast-feed-dev --region="$REGION" --max-instances=1 --max=1
```

A second way to read the values is the console: Cloud Run, the service `linkcast-feed-dev`, Revisions for the revision and the "Service scaling" tab for the service. The `--format` paths above are verified on the first run; if one prints nothing, read the value in the console and, if it is not 1, run the fix above.

Keep the address in a shell variable of the same session:

```bash
SERVICE_URL=$(gcloud run services describe linkcast-feed-dev --region="$REGION" --format='value(status.url)')
```

A new user starts with the welcome episode (#267), so publish its template first ([ctl.md](ctl.md#the-welcome-episode)). It needs Text-to-Speech, which Terraform enables:

```bash
printf 'Text file: '; read -r WELCOME_TEXT; ./linkcast-ctl.sh welcome publish "$WELCOME_TEXT" --env dev
```

Then create your user with the two service tokens ([users.md](users.md), "Tokens"). The command prints your feed address and your sending token once, writes the service tokens to the two secrets, and does not print them. Run it from your own terminal, at the root of the checkout:

```bash
./linkcast-ctl.sh user add "$(gcloud config get account)" --env dev --service-tokens
FEED_TOKEN=$(gcloud secrets versions access latest --secret="$FEED_TOKEN_SECRET")
```

`FEED_TOKEN` is the maintainer's feed service token, for steps 11 and 12. Read it into the shell variable only, never into a file or a message.

## Step 11: Checks from the shell

Run each check and compare with the expected status:

```bash
# Feed with the right token: 200
curl -s -o /dev/null -w '%{http_code}\n' "$SERVICE_URL/feed/$FEED_TOKEN/feed.xml"

# MP3 with the right token and a byte range: 206
curl -s -o /dev/null -w '%{http_code}\n' -H 'Range: bytes=0-1023' \
  "$SERVICE_URL/feed/$FEED_TOKEN/episodes/test-episode.mp3"

# Wrong token: 404 for both
curl -s -o /dev/null -w '%{http_code}\n' "$SERVICE_URL/feed/wrong-token/feed.xml"
curl -s -o /dev/null -w '%{http_code}\n' "$SERVICE_URL/feed/wrong-token/episodes/test-episode.mp3"

# No token: 404 for both
curl -s -o /dev/null -w '%{http_code}\n' "$SERVICE_URL/feed/feed.xml"
curl -s -o /dev/null -w '%{http_code}\n' "$SERVICE_URL/feed//feed.xml"
curl -s -o /dev/null -w '%{http_code}\n' "$SERVICE_URL/episodes/test-episode.mp3"

# Cover with the right token: 200 image/png
curl -s -o /dev/null -w '%{http_code} %{content_type}\n' \
  "$SERVICE_URL/feed/$FEED_TOKEN/linkcast-cover-v1.png"

# Cover with a wrong token: 404
curl -s -o /dev/null -w '%{http_code}\n' "$SERVICE_URL/feed/wrong-token/linkcast-cover-v1.png"

# The episode through the file route (only .png files are served there): 404
curl -s -o /dev/null -w '%{http_code}\n' "$SERVICE_URL/feed/$FEED_TOKEN/test-episode.mp3"
```

Expected output, in order: `200`, `206`, then `404` five times, then `200 image/png`, then `404` twice. If a result differs, stop: the first two failing means the deploy or the bucket access is wrong, and `200 image/png` missing means the cover was not uploaded under the name the feed uses (step 8); a 200 or 206 where a 404 is expected is a bug in the service: open an issue, fixed by a PR to `main`.

Also check that the request log is not recording the token: in Logging, the log `run.googleapis.com/requests` of the service `linkcast-feed-dev` must show no new entries for these requests.

## Step 12: Castamatic test (PA16)

Done on the iPhone. The full address is the feed address that `user add` printed, or `<SERVICE_URL>/feed/<FEED_TOKEN>/feed.xml`; send it to the phone by a private channel you trust and do not post it anywhere. Do not send it through apps that fetch link previews on their servers. If you print the address in a terminal on the Mac, the token stays in the scrollback, so close the window afterwards.

The feed lists only the episodes of your links, so it holds only the welcome episode until the pipeline is set up ([pipeline.md](pipeline.md)): the test episode is served but listed nowhere. Set up the pipeline first, then send one real link with your sending token ([digest-sender.md](digest-sender.md)).

1. **Subscribe with the token in the address.** In Castamatic add a podcast by address and paste the full address. Expected: the show "LinkCast (dev)" appears with the episode of your link and with its cover.
2. **Download with the same token.** Download the episode and play it to the end. Expected: it downloads and plays; the service's log shows `episode` requests answered 200 or 206.
3. **Refresh in the background.** Send a second link and do not open Castamatic. Expected: within a few hours it shows the second episode (notification or badge).

4. **The token is required.** From Safari on the iPhone or from the shell, the feed and the MP3 with a wrong token and without a token answer 404 (the checks of step 11).
5. **Who fetches the feed.** The user agents in the service's own log, for the `feed` requests and for the `file` requests of the cover, tell whether the refresh and the artwork come from the iPhone or from Castamatic's own servers (an app may fetch the artwork from its own servers). If it comes from their servers, the token leaves your devices: record this and decide whether it is acceptable.

### Recording the outcome

Write a comment on issue #1 with one line per point, each marked works, does not work, or notes. Never include the token, the service address, the project id or the bucket name. Example shape:

```text
PA16 outcome
1. Subscribe: works
2. Download: works
3. Background refresh: works / does not work (notes)
4. Token required (404 without it): works
5. Who fetches the feed: iPhone / Castamatic servers (decision)
```

### If it fails

- Points 1 or 2 fail: D15 and D20 do not stand as written. This is the maintainer's decision: try another podcast app (only the test changes), or open an issue to change D15 (HTTP Basic authentication or another mechanism), which needs its own design. Nothing else is decided until you do.
- Only point 3 fails: D15 and D20 stand. Record that new episodes appear only when Castamatic is opened, and decide whether that is enough for the MVP.
- Point 4 fails: it is a bug in the service: open an issue, fixed by a PR to `main`.
- A problem found by the checks of step 11 is a new issue and a PR to `main`.

## Moving from setup.sh to gcp.env

For a maintainer who has a local `setup.sh` from before #179. No session reads or converts that file; you do it by hand, in this order:

1. In the checkout, run `git pull --ff-only` on `main` first, and only then create `config/dev/gcp.env`. On an older `main` git does not ignore it, so the working tree would not be clean and the deploy scripts would refuse to run.
2. Copy the template and fill it in: `cp config/dev/gcp.example.env config/dev/gcp.env`, then type into it the values of `PROJECT_ID`, `REGION`, `BUCKET_NAME` and `PIPELINE_BUCKET` from the old file. These lines stay; `export` goes, because it is a plain `NAME=value` list.
3. These lines do not move: `SA` (the name of the service account is `FEED_SA` in `config/<env>/app.env`), `IMAGE` (the commands and the scripts compose the address from `REGION` and `PROJECT_ID`) and `NOTION_TOKEN_VALUE`, `DIGEST_PARENT_PAGE_ID` and `DIGEST_TITLE_PREFIX` (values of the digest reader, removed by #252).
4. Run `git status --short`, which must print nothing. Then run `./gcp-deploy.sh --env dev` and `./pipeline-deploy.sh --env dev`: a line that is not `NAME=value` stops them with its number, before anything changes.
5. When both ran, delete the old file with `rm setup.sh`.

## Updating the service

After a merge to `main`, `gcp-deploy.sh` rebuilds the image with Cloud Build, redeploys the service and runs the checks of step 11, in one command. You run it yourself, in Terminal.app on the Mac, from the checkout. Worker sessions run it for `dev` only, in agents' mode, as [the workflow document](../docs/maintainer-agent-workflow.md#gcp-access-of-the-sessions) allows; the rest of this section describes your own run. Your `gcloud` login is the one of your own terminal, kept in a separate configuration directory (set-up item 6 of [the workflow document](../docs/maintainer-agent-workflow.md)).

Run it from your own terminal, logged in with `gcloud` there. The script never logs in or out:

```bash
./gcp-deploy.sh --env dev
```

`--env` takes `dev` or `prod`, with no default; anything else is refused. For `prod`, see [prod-deploy.md](prod-deploy.md). The script deploys `linkcast-feed-<env>` with `AUDIO_PREFIX=<env>/`, the `FEED_TITLE` of `config/<env>/app.env`, the account `FEED_SA` of `config/<env>/app.env` and no secret, and its checks read `<env>/test-episode.mp3`, so that file and the cover must be in the folder: your run uploads each if missing, never over an existing one, and deploys the service public. The checks with the feed token run only when that secret has an enabled version.

What it needs:

- The Google Cloud CLI (`gcloud`), `git` and `curl` installed on the Mac. Installing the CLI is not a login.
- `config/<env>/gcp.env`, with the same values as for the steps above (the script reads it and `config/<env>/app.env` as data and never runs them; it stops with the number of a line that is not `NAME=value`).
- A clean checkout: the script brings it to the latest `main` and refuses to run with local changes.
- An active gcloud account in your own terminal, and no application default credentials in the default configuration `~/.config/gcloud`. `linkcast-ctl` uses the same login and needs none.

What it does and prints: the steps run in this order: `terminal` (refuses to run in a session or without a terminal), `checkout` (clean tree, then the pull of `main`), `config`, `confirm`, `variables`, `account`, `build`, `deploy`, `files`, `checks`, `result` and `cleanup`. The `confirm` step comes after the pull: it prints what the run will do and asks you to type `deploy`. After a wrong word it says that nothing has changed and asks again. Enter cancels, with a non-zero exit code and no `FAILED` line. The script does not print a line for each step: it prints `check ok` or `check FAILED` for each check of step 11, and on a failure `FAILED at step: <name>`. The image is tagged with the commit. The service is deployed with a maximum of one instance, and the checks of step 11 must pass. At the end it prints the revision name and the image tag. The feed token, the service address and the project id are never printed. The cleanup deletes the Cloud Build bucket; the Cloud Build API stays enabled. In agents' mode the script asks for no `deploy`, deploys only a clean checkout at `origin/main` (or, with `--branch <name>`, at the pushed commit of a reviewed branch: [Deploying a branch](agents-access.md#deploying-a-branch)) and only to `dev`, refuses unless `gcloud` impersonates `AGENT_SA`, builds as `AGENT_SA` with its source and logs under `dev/build/` of the pipeline bucket, never enables or lists APIs, and never reads the feed token: it runs the checks that need no token and says it skipped the others.

If it fails:

- It names the step that failed. After the `account` step, on every failure it keeps a log folder outside the repository and prints its path (the last lines). Read the log, then delete the folder: it can contain the project id and the service address.
- If the `cleanup` step failed, finish it by hand on the Mac, in the same terminal, because the commands need the login. The commands of step 9 do not fit here as written (they rely on the project set in the shell and on the API list of that step), so use these. Load the variables, then delete the Cloud Build bucket. Of the two `gcloud storage rm` commands one prints an error, because only one of the two bucket name forms exists; that is fine:

  ```bash
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_ID:?}_cloudbuild"
  gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_ID:?}_${REGION:?}_cloudbuild"
  gcloud storage ls --project "$PROJECT_ID" | grep _cloudbuild
  ```

  The `grep` should print nothing.
- A `PERMISSION_DENIED` that persists after the retries is not fixed by granting roles: stop and open an issue.

## The feed URL

To subscribe in a podcast app, or to check the feed, the URL is `<service address>/feed/<feed token>/feed.xml`. `scripts/feed-url.sh` builds the maintainer's one, with the feed service token: it gives their episodes only. It builds it and puts it in the clipboard (#172), for the environment given with `--env`:

```bash
scripts/feed-url.sh --env dev
```

The address is on the [custom domain](ui.md#custom-domains-the-maintainer) `FEED_DOMAIN`, when it is set, or the one of `linkcast-feed-<env>` on Cloud Run. The script reads the secret `FEED_TOKEN_SECRET` of `config/<env>/app.env` from Secret Manager (it takes `PROJECT_ID` and `REGION` from `config/<env>/gcp.env`, whatever the shell holds), so `gcloud` must be logged in. The URL contains the feed token, so the script prints only a confirmation; `--print` shows the URL too. Paste it in the app, and do not keep it in a file or a message. The token stays in the clipboard (and in a clipboard manager, if you use one) until you copy something else.

## Regenerating the token

This replaces the maintainer's feed service token. A user's own token is regenerated in "Connections" of the page ([users.md](users.md), "A leaked token"). Add a new random version of the secret:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32), end='')" \
  | gcloud secrets versions add "$FEED_TOKEN_SECRET" --data-file=-
```

Then write its hash in the field `service_feed_token` of your entry, in the Firestore console:

```bash
gcloud secrets versions access latest --secret="$FEED_TOKEN_SECRET" | shasum -a 256
```

The old service token stops working at once, with no deploy. Before running the checks of step 11 again, read the new token into the shell variable:

```bash
FEED_TOKEN=$(gcloud secrets versions access latest --secret="$FEED_TOKEN_SECRET")
```

## Changing the cover

A new cover always gets a new name, so that apps fetch the new image instead of keeping the old one (the service tells them to cache it for a year). Upload the new PNG under the next number, point the service at it, and check it:

```bash
gcloud storage cp assets/cover-art/linkcast-cover-3000.png "gs://$BUCKET_NAME/dev/linkcast-cover-v2.png"

gcloud run services update linkcast-feed-dev --region="$REGION" \
  --update-env-vars=COVER_FILE=linkcast-cover-v2.png
```

Expected: a completion line for the upload, then a new revision serving 100 percent of traffic. Run the cover check of step 11 again with the new name (read the token into the shell variable first if the session is new); it must print `200 image/png`. Refresh the show in the podcast app. The old object can be deleted once the app shows the new cover.

**For a project that already exists** (set up before the cover), run in this order: the cover upload command of step 8, set `COVER_FILE` as above, then run `./gcp-deploy.sh --env dev` as described in [Updating the service](#updating-the-service) instead of steps 9 to 11 (new image, deploy, checks), then refresh the show in the podcast app.

## Teardown

If the project is abandoned, remove every resource of this runbook. If the Cloud Build fallback of step 9 was used and not cleaned up, start with it. The first line prints an error if one of the variables is empty (for example after skipping the loading line). In an interactive shell it does not stop the lines pasted after it, so if you see the error, stop, run the loading line and start again; the `:?` in the bucket address then refuses an empty name as well:

```bash
: "${PROJECT_ID:?}" "${REGION:?}" "${BUCKET_NAME:?}"
gcloud services disable cloudbuild.googleapis.com
gcloud storage rm --recursive "gs://${PROJECT_ID:?}_cloudbuild"
gcloud storage ls | grep _cloudbuild
```

The `grep` should print nothing: if it prints a bucket (recent gcloud versions may name it `<project id>_<region>_cloudbuild`), delete that one too. If gcloud refuses to disable the API because another service depends on it, check what depends on it before using `--force`, which also disables the services that depend on it.

Terraform manages the bucket, Firestore, the secret, the repository, the account, the grants, the exclusions and the budget. **Leave Terraform first** ("Going back in `dev`" in [terraform-dev.md](terraform-dev.md)), or the next `apply` creates them again.

Then, in this order (these lines are for `dev`; for `prod`, see "Going back" in [terraform.md](terraform.md); remove the [pipeline](pipeline.md#pipeline-teardown) first if it was set up):

```bash
gcloud run services delete linkcast-feed-dev --region="$REGION"
gcloud artifacts repositories delete linkcast --location="$REGION"
gcloud secrets delete "$FEED_TOKEN_SECRET"
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/datastore.viewer --condition=None
gcloud storage rm --recursive "gs://${BUCKET_NAME:?}"
gcloud firestore databases update --database='(default)' --no-delete-protection
gcloud firestore databases delete --database='(default)'
gcloud iam service-accounts delete "${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com"
```

Then in the console: delete the Logging exclusions `linkcast-request-log` and `linkcast-ui-address` from the `_Default` sink, delete the budget `LinkCast dev`, and optionally disable the APIs of the foundations. The `delete` commands ask for confirmation; `gcloud storage rm` does not, so read the bucket name before you press Enter. The bucket and secret bindings disappear with the bucket and the secret.

At the end, delete the local files that held the real values:

```bash
rm -f config/dev/gcp.env "$HOME/apis-before.txt"
```
