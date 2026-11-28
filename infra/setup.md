# Runbook: GCP project and Castamatic test

This runbook sets up the LinkCast infrastructure of issue #1 and proves that the privacy model (feed token in the address, private bucket) works in Castamatic. **The maintainer runs it by hand**, from the Google Cloud console and from Cloud Shell. Sessions never run any of it.

![Architecture of #1](../docs/diagrams/issue-1-architecture.svg)

This runbook is the single source of truth for the setup. It can be run again, unchanged, from `main` on a new project: every command uses shell variables, set once from a local file. Read the whole runbook before starting. Do the steps in order: the Logging exclusion (step 3) must exist before the service is deployed (step 10), so that no request carrying the token is ever logged.

## Variables

Nothing real is written in this repository, which is public. Every command uses the shell variables below, which you set from a local file (see "Before you start"), so commands can be pasted unchanged. Never paste a real value on GitHub.

| Variable | Meaning |
|---|---|
| `PROJECT_ID` | The id of the existing GCP project named LinkCast |
| `REGION` | The region of every regional resource (`europe-west1`) |
| `BUCKET_NAME` | A globally unique bucket name you choose (used in step 5) |
| `SA` | The address of the service account of step 4; derived from `PROJECT_ID` |
| `IMAGE` | The full name of the container image of step 9; derived from `REGION` and `PROJECT_ID` |

Two more values are read from GCP into the shell and are never written in a file: `FEED_TOKEN` (step 7) and `SERVICE_URL` (step 10). In a new Cloud Shell session, go back to the checkout and load the variables again, then repeat the two read lines you need:

```bash
cd linkcast && source setup.sh
```

The only angle-bracket placeholders left are in prose, where a value is typed in the console (step 1: the project id in the budget scope; step 9: the name `<project id>_cloudbuild` of the Cloud Build bucket) or described in words (the full feed address of step 12). They are never in a command.

## Choices of the design

- Region: `europe-west1` (Belgium) for every regional resource. The location of the bucket and of Firestore cannot be changed afterwards.
- Budget: **$5 per month**, with alerts at 50%, 90% and 100% of actual spending and at 100% of forecast spending.
- Service account `linkcast-run` gets `roles/datastore.user` in step 6. It is not used by #1; it is granted now so that later issues need no other IAM change. You may skip that one binding and grant it later.
- Cloud Run: minimum 0 and maximum 1 instance, 512 MiB, 1 vCPU, CPU only during requests.
- Cloud Build is a fallback of step 9 for the first setup, used when Docker cannot push the image, and the build of every run of `gcp-deploy.sh` ("Updating the service"). Only the resources and IAM roles named here are created, with one temporary exception: the Cloud Build API and its bucket, enabled and removed again within step 9 or within each run of the script. No service account key is ever created.

## Before you start

In Cloud Shell, clone `main`, make your local copy of the variables file, fill it in, load it and open the project:

```bash
git clone https://github.com/nuccio/linkcast.git && cd linkcast
cp infra/env.example.sh setup.sh
```

Edit `setup.sh` with a text editor: set `PROJECT_ID` and `BUCKET_NAME` (and `REGION` if you chose another one). Git ignores `setup.sh`, so the real values stay out of every commit; never commit it, force-add it or paste it anywhere. Then:

```bash
source setup.sh
git check-ignore setup.sh
gcloud config set project "$PROJECT_ID"
gcloud config set run/region "$REGION"
```

Expected: `git check-ignore` prints `setup.sh` (it is ignored), then `Updated property [core/project].` and `Updated property [run/region].`

## Step 1: Budget with alerts

In the console: Billing, select the billing account, Budgets & alerts, Create budget.

- Scope: only the project `<PROJECT_ID>`, all services. The console does not read your shell: type the real project id there (`echo "$PROJECT_ID"` prints it).
- Amount: specified amount, **$5** per month.
- Alert thresholds: 50% actual, 90% actual, 100% actual and 100% forecasted.
- Notifications: e-mail to the billing account administrators.

Expected: the budget appears in the list with four alert thresholds. The budget only warns; it does not stop spending.

## Step 2: Enable the APIs

```bash
gcloud services enable run.googleapis.com firestore.googleapis.com \
  secretmanager.googleapis.com artifactregistry.googleapis.com
```

Expected: `Operation "operations/..." finished successfully.` Cloud Storage and Logging are already enabled. Do not enable Cloud Translation or Text-to-Speech: they are not part of #1.

### Keep Cloud Trace off

Cloud Run trace spans carry the request URL, and so the feed token. Before the deploy, check that Cloud Trace is not enabled and disable it if it is:

```bash
gcloud services list --enabled --filter=cloudtrace.googleapis.com
gcloud services disable cloudtrace.googleapis.com
```

Run the second command only if the first one lists the API. Expected after that: the first command prints nothing.

## Step 3: Logging exclusion for the request log

Cloud Run's automatic request log records the full address, and so the token. Exclude it now, before the service exists.

In the console: Logging, Logs Router: edit the `_Default` sink, and under "Exclusion filters" add:

- Name: `linkcast-request-log`
- Filter:

```text
resource.type="cloud_run_revision"
resource.labels.service_name="linkcast"
logName="projects/$PROJECT_ID/logs/run.googleapis.com%2Frequests"
```

The console does not expand `$PROJECT_ID`. This line prints the filter with the real project id, to copy into the console (the output is for your terminal only, never for GitHub):

```bash
printf '%s\n' 'resource.type="cloud_run_revision"' 'resource.labels.service_name="linkcast"' "logName=\"projects/$PROJECT_ID/logs/run.googleapis.com%2Frequests\""
```

An equivalent form of the last line is `log_id("run.googleapis.com/requests")`.

Expected: the exclusion is listed on the `_Default` sink, enabled. The service's own one-line logs (route, status, size, user agent; never the path) are in a different log and are not excluded. If this step is missed and the service has already been used, the token is in the logs: regenerate it (see "Regenerating the token").

## Step 4: Service account

```bash
gcloud iam service-accounts create linkcast-run \
  --display-name="LinkCast Cloud Run service"
```

Expected: `Created service account [linkcast-run].` The address of the new account is what `$SA` holds.

## Step 5: Bucket

```bash
gcloud storage buckets create "gs://$BUCKET_NAME" \
  --location="$REGION" \
  --uniform-bucket-level-access \
  --public-access-prevention

gcloud storage buckets add-iam-policy-binding "gs://$BUCKET_NAME" \
  --member="serviceAccount:$SA" \
  --role="roles/storage.objectViewer"
```

Expected: a `Creating` line with your bucket name, then the updated IAM policy listing the binding. The bucket is private; only `linkcast-run` can read it, and only this bucket.

## Step 6: Firestore

```bash
gcloud firestore databases create --location="$REGION" --type=firestore-native

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$SA" \
  --role="roles/datastore.user" --condition=None
```

Expected: the `(default)` database is created in Native mode and stays empty; the policy output lists `roles/datastore.user` for `linkcast-run`. #1 writes nothing in it.

## Step 7: Secret with the feed token

Make the token in Cloud Shell and store it directly, without printing it. **The replication policy of a secret cannot be changed after the secret is created: choose now.** The default is automatic replication (what the first setup used):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32), end='')" \
  | gcloud secrets create feed-token --data-file=-
```

To keep the secret in the region only, run this command instead of the one above:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32), end='')" \
  | gcloud secrets create feed-token --data-file=- \
    --replication-policy=user-managed --locations="$REGION"
```

Then give the service account access:

```bash
gcloud secrets add-iam-policy-binding feed-token \
  --member="serviceAccount:$SA" \
  --role="roles/secretmanager.secretAccessor"
```

Expected: `Created secret [feed-token].`, `Created version [1] of the secret [feed-token].`, then the policy listing the binding. To use the token in steps 11 and 12 read it into a shell variable of the same Cloud Shell session, never into a file or a message:

```bash
FEED_TOKEN=$(gcloud secrets versions access latest --secret=feed-token)
```

Never write the token in the repository, on GitHub or in a chat.

## Step 8: Upload the test episode and the cover

```bash
gcloud storage cp infra/test-episode.mp3 "gs://$BUCKET_NAME/test/test-episode.mp3"
```

Expected: a `Copying file://infra/test-episode.mp3 to ...` line with the destination in your bucket, and a completion line.

Then upload the cover, from the checkout:

```bash
gcloud storage cp assets/cover-art/linkcast-cover-3000.png "gs://$BUCKET_NAME/test/linkcast-cover-v1.png"
```

Expected: a `Copying file://assets/cover-art/linkcast-cover-3000.png to ...` line with the destination in your bucket, and a completion line. The name must be the one the feed uses: the setting `COVER_FILE`, which defaults to `linkcast-cover-v1.png`. The deploy command of step 10 does not set it, so the default applies.

## Step 9: Artifact Registry and image

```bash
gcloud artifacts repositories create linkcast \
  --repository-format=docker --location="$REGION"
```

Expected: `Created repository [linkcast].` Now add a cleanup policy that keeps the last 2 images. A `Keep` policy alone deletes nothing, so the file has a `Delete` policy for everything else next to it. Create `~/cleanup.json` in Cloud Shell (your home directory, outside the repository):

```bash
cat > "$HOME/cleanup.json" <<'EOF'
[
  {
    "name": "keep-last-2",
    "action": {"type": "Keep"},
    "mostRecentVersions": {"keepCount": 2}
  },
  {
    "name": "delete-others",
    "action": {"type": "Delete"},
    "condition": {"tagState": "any"}
  }
]
EOF
```

```bash
gcloud artifacts repositories set-cleanup-policies linkcast \
  --location="$REGION" --policy="$HOME/cleanup.json" --no-dry-run
```

Expected: the command prints the two policies (`keep-last-2` and `delete-others`) now set on the repository; any image beyond the 2 most recent is deleted. Then build and push the image with Docker in Cloud Shell (it uses your own login and adds no IAM):

```bash
gcloud auth configure-docker "${REGION}-docker.pkg.dev"
docker build -t "$IMAGE" .
docker push "$IMAGE"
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
   gcloud builds submit --tag "$IMAGE" --region="$REGION" .
   ```

   It asks to enable the Cloud Build API: answering yes is your choice at run time. Right after the API is enabled a `PERMISSION_DENIED` can appear: wait a few minutes and retry. If it persists, stop. Do not grant roles to any account: that is an IAM change, which needs its own issue.

   The command creates a bucket named `<project id>_cloudbuild`, uploads the checkout to it (filtered by `.gitignore`, because the repository has no `.gcloudignore`, so the local `setup.sh` is not uploaded) and runs the build as a Google-managed service account, not as `linkcast-run`.

3. Check that the image is there (the `v1` tag is listed):

   ```bash
   gcloud artifacts docker images list "${REGION}-docker.pkg.dev/$PROJECT_ID/linkcast" --include-tags
   ```

4. Remove what the fallback added:

   ```bash
   gcloud services disable cloudbuild.googleapis.com
   gcloud storage rm --recursive "gs://${PROJECT_ID:?}_cloudbuild"
   gcloud services list --enabled --format='value(config.name)' | sort | diff ~/apis-before.txt -
   gcloud storage ls | grep _cloudbuild
   ```

   The last command lists every API enabled since point 1 of this fallback. Any API listed there with `>` was enabled together with Cloud Build: disable it the same way. Cloud Trace must stay off in any case. The `grep` at the end should print nothing: if it prints a bucket (recent gcloud versions may name it `<project id>_<region>_cloudbuild`), delete that one too.

   If gcloud refuses to disable an API because another service depends on it, check what depends on it before using `--force`, which also disables the services that depend on it.

## Step 10: Deploy the service

```bash
gcloud run deploy linkcast \
  --image="$IMAGE" \
  --region="$REGION" \
  --service-account="$SA" \
  --set-env-vars="AUDIO_BUCKET=$BUCKET_NAME,AUDIO_PREFIX=test/" \
  --set-secrets=FEED_TOKEN=feed-token:latest \
  --min-instances=0 --max-instances=1 \
  --memory=512Mi --cpu=1 --cpu-throttling \
  --allow-unauthenticated
```

Expected: `Service [linkcast] revision [linkcast-00001-...] has been deployed and is serving 100 percent of traffic.` and a line `Service URL: ...`. Public access (`roles/run.invoker` for `allUsers` on this service only) is needed because a podcast app cannot log in; the token is the protection. If the command asks to enable an API or to create a repository, answer no and stop: it means a step above was missed.

**`--max-instances=1` must be in the command.** Without it Cloud Run applies its own default maximum (the first setup ended up with 20), and the cost ceiling of the design is lost. Check the maximum of the live revision; the expected output is `1`:

```bash
gcloud run services describe linkcast --region="$REGION" \
  --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale")'
```

If it prints `1`, you are done. If it prints another value, run this fix:

```bash
gcloud run services update linkcast --region="$REGION" --max-instances=1
```

A second way to read the value is the console: Cloud Run, the service `linkcast`, Revisions. The `--format` path above is verified on the first run; if it prints nothing, read the value in the console and, if it is not 1, run the fix above.

Keep the address in a shell variable of the same session:

```bash
SERVICE_URL=$(gcloud run services describe linkcast --region="$REGION" --format='value(status.url)')
```

## Step 11: Checks from Cloud Shell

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

Check that Cloud Trace is still off (the deploy must not have turned it on):

```bash
gcloud services list --enabled --filter=cloudtrace.googleapis.com
```

Expected: empty output.

Also check that the request log is not recording the token: in Logging, the log `run.googleapis.com/requests` of the service `linkcast` must show no new entries for these requests.

## Step 12: Castamatic test (PA16)

Done on the iPhone. The full address is `<SERVICE_URL>/feed/<FEED_TOKEN>/feed.xml`; send it to the phone by a private channel you trust and do not post it anywhere. Do not send it through apps that fetch link previews on their servers.

1. **Subscribe with the token in the address.** In Castamatic add a podcast by address and paste the full address. Expected: the show "LinkCast (test)" appears with one episode and with its cover.
2. **Download with the same token.** Download the test episode and play it to the end. Expected: it downloads and plays; the service's log shows `episode` requests answered 200 or 206.
3. **Refresh in the background.** In Cloud Shell upload a second copy under another name, without deploying:

   ```bash
   gcloud storage cp "gs://$BUCKET_NAME/test/test-episode.mp3" "gs://$BUCKET_NAME/test/test-episode-2.mp3"
   ```

   Do not open Castamatic. Expected: within a few hours it shows the second episode (notification or badge). Then delete the second copy:

   ```bash
   gcloud storage rm "gs://$BUCKET_NAME/test/test-episode-2.mp3"
   ```

4. **The token is required.** From Safari on the iPhone or from Cloud Shell, the feed and the MP3 with a wrong token and without a token answer 404 (the checks of step 11).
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

## Updating the service

After a merge to `main`, `gcp-deploy.sh` rebuilds the image with Cloud Build, redeploys the service and runs the checks of step 11, in one command. You run it yourself, in Terminal.app on the Mac, from the checkout. No session ever runs it. Deploy when no session is working: between the login and its revocation, the login sits in the usual gcloud configuration, where any process of your macOS user can use it.

The three commands are one sequence. Type the first and the last by hand, the script never logs in or out:

```bash
gcloud auth login
./gcp-deploy.sh
gcloud auth revoke --all
```

Run the last one also when the script fails or stops.

What it needs:

- The Google Cloud CLI (`gcloud`), `git` and `curl` installed on the Mac. Installing the CLI is not a login.
- `setup.sh` in the checkout root, with the same values as in Cloud Shell (the script reads it as data and never runs it).
- A clean checkout: the script brings it to the latest `main` and refuses to run with local changes.
- An active gcloud account, which is the login you just made, and no application default credentials.

What it does and prints: the steps run in this order: `terminal` (refuses to run in a session or without a terminal), `checkout` (clean tree, then the pull of `main`), `confirm`, `variables`, `account`, `build`, `deploy`, `checks`, `result` and `cleanup`. The `confirm` step comes after the pull: it prints what the run will do and asks you to type `deploy`; anything else ends the run with nothing changed. The script does not print a line for each step: it prints `check ok` or `check FAILED` for each check of step 11, and on a failure `FAILED at step: <name>`. The image is tagged with the commit. The service is deployed with a maximum of one instance, and the checks of step 11 must pass. At the end it prints the revision name and the image tag, and as its last line `Now run: gcloud auth revoke --all`. The feed token, the service address and the project id are never printed. The cleanup disables the Cloud Build API again only if this run enabled it (it leaves it as it was otherwise), deletes its bucket and compares the enabled APIs with the list taken before the build.

If it fails:

- It names the step that failed. After the `account` step, on every failure it keeps a log folder outside the repository and prints its path (the last lines before the reminder). Read the log, then delete the folder: it can contain the project id and the service address.
- If the `cleanup` step failed, finish it by hand on the Mac, in the same terminal and **before** `gcloud auth revoke --all`, because the commands need the login. The commands of step 9 do not fit the Mac as written (they assume Cloud Shell), so use these. Load the variables, then disable Cloud Build and delete its bucket. The disable is needed only if the script enabled the API (it was not enabled before the run). Of the two `gcloud storage rm` commands one prints an error, because only one of the two bucket name forms exists; that is fine:

  ```bash
  source setup.sh
  gcloud services disable cloudbuild.googleapis.com --project "$PROJECT_ID"
  gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_ID:?}_cloudbuild"
  gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_ID:?}_${REGION:?}_cloudbuild"
  gcloud storage ls --project "$PROJECT_ID" | grep _cloudbuild
  gcloud services list --enabled --project "$PROJECT_ID" --format='value(config.name)' | sort
  ```

  The `grep` should print nothing. The script printed the names of the APIs that differ from before the run: compare the last list with them, and disable any API that was enabled together with Cloud Build the same way as the first command. Cloud Trace must stay off in any case. Only then run `gcloud auth revoke --all`.
- A `PERMISSION_DENIED` that persists after the retries is not fixed by granting roles: stop and open an issue.
- Do not skip `gcloud auth revoke --all`.

## Regenerating the token

Add a new version and deploy a new revision. The old address stops working and Castamatic must be subscribed again.

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32), end='')" \
  | gcloud secrets versions add feed-token --data-file=-

gcloud run services update linkcast --region="$REGION" \
  --set-secrets=FEED_TOKEN=feed-token:latest
```

Expected: `Created version [2] of the secret [feed-token].` and a new revision serving 100 percent of traffic. Before running the checks of step 11 again, read the new token into the shell variable (the old value no longer works):

```bash
FEED_TOKEN=$(gcloud secrets versions access latest --secret=feed-token)
```

## Changing the cover

A new cover always gets a new name, so that apps fetch the new image instead of keeping the old one (the service tells them to cache it for a year). Upload the new PNG under the next number, point the service at it, and check it:

```bash
gcloud storage cp assets/cover-art/linkcast-cover-3000.png "gs://$BUCKET_NAME/test/linkcast-cover-v2.png"

gcloud run services update linkcast --region="$REGION" \
  --update-env-vars=COVER_FILE=linkcast-cover-v2.png
```

Expected: a completion line for the upload, then a new revision serving 100 percent of traffic. Run the cover check of step 11 again with the new name (read the token into the shell variable first if the session is new); it must print `200 image/png`. Refresh the show in the podcast app. The old object can be deleted once the app shows the new cover.

**For a project that already exists** (set up before the cover), run in this order: the cover upload command of step 8, set `COVER_FILE` as above, then run `./gcp-deploy.sh` as described in [Updating the service](#updating-the-service) instead of steps 9 to 11 (new image, deploy, checks), then refresh the show in the podcast app.

## Teardown

If the project is abandoned, remove every resource of this runbook. If the Cloud Build fallback of step 9 was used and not cleaned up, start with it. The first line prints an error if one of the variables is empty (for example after skipping `source setup.sh`). In an interactive shell it does not stop the lines pasted after it, so if you see the error, stop, run `source setup.sh` and start again; the `:?` in the bucket address then refuses an empty name as well:

```bash
: "${PROJECT_ID:?}" "${REGION:?}" "${BUCKET_NAME:?}" "${SA:?}"
gcloud services disable cloudbuild.googleapis.com
gcloud storage rm --recursive "gs://${PROJECT_ID:?}_cloudbuild"
gcloud storage ls | grep _cloudbuild
```

The `grep` should print nothing: if it prints a bucket (recent gcloud versions may name it `<project id>_<region>_cloudbuild`), delete that one too. If gcloud refuses to disable the API because another service depends on it, check what depends on it before using `--force`, which also disables the services that depend on it.

Then, in this order:

```bash
gcloud run services delete linkcast --region="$REGION"
gcloud artifacts repositories delete linkcast --location="$REGION"
gcloud secrets delete feed-token
gcloud storage rm --recursive "gs://${BUCKET_NAME:?}"
gcloud firestore databases delete --database='(default)'
```

Before the service account is deleted, remove its project-level binding (the deletion does not remove it, and it would stay in the policy as a deleted account):

```bash
gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$SA" \
  --role="roles/datastore.user" --condition=None

gcloud iam service-accounts delete "$SA"
```

Then in the console: delete the Logging exclusion `linkcast-request-log` from the `_Default` sink, delete the budget, and optionally disable the APIs enabled in step 2 (Cloud Trace must stay off). The `delete` commands ask for confirmation; `gcloud storage rm` does not, so read the bucket name before you press Enter. The bucket and secret bindings disappear with the bucket and the secret.

At the end, delete the local files that held the real values:

```bash
rm -f setup.sh "$HOME/cleanup.json" "$HOME/apis-before.txt"
```
