# Runbook: the digest reader (#151)

The digest routine writes one Notion page a day, a child of a parent page, with at most a few numbered items: a link and a brief each. The private Cloud Run function `linkcast-digest-reader-<env>`, started by the Cloud Scheduler job of the same name every day at 08:30 Europe/Rome, reads the page of the day through the Notion API and starts one execution of `linkcast-episode-<env>` per item, with `{"url", "brief"}`, as the entry does. It does not call the entry and needs no API secret. It starts at most `DIGEST_MAX_ITEMS` executions per environment and day (`config/<env>.env`: 20 in `dev`, 5 in `prod`), and keeps what it did in the Firestore document `digest_imports/<env>-<YYYY-MM-DD>`, so a second run on the same day starts only the items not started yet. **The maintainer runs this runbook by hand**, from their own terminal. Sessions never run it.

The commands are for `dev`. `pipeline-deploy.sh` refuses `prod digest-reader` until the prod values are agreed (Decision 3 of #151). The Notion token lives only in Secret Manager; the page id and the title prefix live only in `gcp.env`.

What the function answers, and logs (never the token, a brief, a URL or the text of a page):

- `200` with the counts `found`, `started`, `skipped` (invalid item), `not_sent` (over the cap), `failed` (the execution did not start), `already` (started by an earlier run); with no page today, `200` and nothing started.
- `503` when Notion answers `429` or `5xx`, times out, or the record cannot be read: run the job again by hand.
- `500` for a Notion `401`, `403` or `404`, logged as a configuration error: check the token and that the integration is connected to the parent page.
- Any other `500` (an error while saving the record, after an execution started): run `./linkcast-ctl.sh digest show` and list the executions before running the job again, since the last execution started may not be in the record and would start again.

## Reader 1: Preconditions

- [ ] #14 is deployed in `dev` (the entry and the workflow work).
- [ ] The budget of the project is raised as Decision 2 of #151 says, or `DIGEST_MAX_ITEMS` is lowered: the cost per article is in [core-workflow.md](../docs/core-workflow.md#cost).
- [ ] The variables are loaded: from the repository root, `set -a; source gcp.env; source config/dev.env; set +a`. The two values of the reader, `DIGEST_PARENT_PAGE_ID` and `DIGEST_TITLE_PREFIX`, are written in Reader 2, before the deploy.
- [ ] `gcloud` is logged in as the owner.
- [ ] The Cloud Scheduler and Secret Manager APIs are enabled:

```bash
gcloud services enable cloudscheduler.googleapis.com secretmanager.googleapis.com --project="$PROJECT_ID"
```

  Enabling Cloud Scheduler enables Cloud Trace too, and Cloud Trace stays on while the scheduler is enabled: do not disable it. See [SECURITY.md](../SECURITY.md) for the accepted risk.

## Reader 2: Notion integration

1. In Notion, open Settings, then Connections, then Develop or manage integrations, and create an internal integration named `LinkCast digest reader (dev)`.
2. Capabilities: tick **Read content** only. Leave update content, insert content, comments and user information unticked. Save.
3. Open the parent page of the digest, then the `...` menu, then Connections, and add the integration. Connect it to that page only: the digest pages are its children, so they are shared with it.
4. Write the two values of the reader in your local `gcp.env`, below the other lines, as two lines like these, then load the variables again with the line of Reader 1:

   ```text
   DIGEST_PARENT_PAGE_ID="<DIGEST_PARENT_PAGE_ID>"
   DIGEST_TITLE_PREFIX="<DIGEST_TITLE_PREFIX>"
   ```

   - `DIGEST_PARENT_PAGE_ID`: on the parent page, open Share, then Copy link. The id is the last 32 letters and digits of the link, before any `?`: take only those, in lowercase, either as they are or in the form 8-4-4-4-12 with dashes, never the whole link.
   - `DIGEST_TITLE_PREFIX`: the start of the title that every digest page shares, copied from a digest page as Notion shows it, up to the date (the date changes every day and is left out). It must not hold `"`, `$`, a backtick, a backslash or `@` (an apostrophe is fine).

   `pipeline-deploy.sh` reads `gcp.env` as data and takes only lines of the form `NAME=value`, with no `export`, no space around `=` and no comment after the value; a value with spaces or `<` `>` is in one pair of quotes. It stops with the number of the line when a line has another form. Check both lines without printing the values:

   ```bash
   grep -cE '^DIGEST_PARENT_PAGE_ID="([0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"$' gcp.env
   grep -cE '^DIGEST_TITLE_PREFIX="[^"@$`\\]+"$' gcp.env
   ```

   Expected: `1` and `1`. A `0` means the line is missing or has another form: write it again as above.
5. Copy the Internal Integration Secret and store it without printing it: paste it at the silent prompt of `read`, then press Enter.

```bash
read -rs NOTION_TOKEN_VALUE
printf '%s' "$NOTION_TOKEN_VALUE" | gcloud secrets create "$NOTION_TOKEN_SECRET" --data-file=- --replication-policy=automatic --project="$PROJECT_ID"
unset NOTION_TOKEN_VALUE
```

Expected: `Created version [1] of the secret [...]`, with the name `NOTION_TOKEN_SECRET`.

## Reader 3: Service account and roles

One account, no keys:

```bash
gcloud iam service-accounts create "$DIGEST_SA" --display-name="LinkCast digest reader (dev)" --project="$PROJECT_ID"
```

The grants, and nothing else (the fourth one, on the function, is in Reader 4, after the deploy creates it):

```bash
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/workflows.invoker" --condition=None
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/datastore.user" --condition=None
gcloud secrets add-iam-policy-binding "$NOTION_TOKEN_SECRET" --project="$PROJECT_ID" \
  --member="serviceAccount:${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

Expected: the updated policies list each binding. `roles/workflows.invoker` starts the executions, `roles/datastore.user` writes `digest_imports`, and the secret role is on the Notion token of this environment only.

## Reader 4: Deploy

From the repository root, in your own terminal:

```bash
./pipeline-deploy.sh dev digest-reader
```

It deploys the private function from source and creates (or updates) the scheduler job: every day at 08:30 Europe/Rome, with an OIDC token of the account `$DIGEST_SA` and no retries. Then let that account, and only it, call the function:

```bash
gcloud run services add-iam-policy-binding linkcast-digest-reader-dev --region="$REGION" --project="$PROJECT_ID" \
  --member="serviceAccount:${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/run.invoker"
gcloud run services get-iam-policy linkcast-digest-reader-dev --region="$REGION" --project="$PROJECT_ID"
```

Expected: the policy has `roles/run.invoker` for `$DIGEST_SA` only, and no `allUsers`. A later deploy keeps the grant.

The deploy reads back both maxima of instances and stops if either is not `1`. To see them yourself:

```bash
gcloud run services describe linkcast-digest-reader-dev --region="$REGION" --project="$PROJECT_ID" --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale",metadata.annotations."run.googleapis.com/maxScale")'
```

Expected: `1` and `1`, the maximum of the revision and the maximum of the service.

## Reader 5: Test run

On a day with a digest page, start the job by hand and read what the reader did:

```bash
gcloud scheduler jobs run linkcast-digest-reader-dev --location="$REGION" --project="$PROJECT_ID"
./linkcast-ctl.sh digest show --env dev
gcloud workflows executions list linkcast-episode-dev --location="$REGION" --project="$PROJECT_ID" --limit=10
```

Expected: `started N of 20`, one execution id per item, and the same ids among the executions. Run the job again, then `digest show` again: nothing new starts and the ids are the same. The log of the function (Cloud Run, `linkcast-digest-reader-dev`) has one line per item and a summary, with no URL or brief.

This run is the acceptance test of #151. To repeat it on the same day in `dev`, delete the record first with `./linkcast-ctl.sh reset digest --env dev` (see [ctl.md](ctl.md)): the next run starts the items again.

## Reader 6: Manual resend

- **The same day** (the job failed, or Notion answered `503`): run the job again with `gcloud scheduler jobs run`, as in Reader 5. Only the items not started yet are sent.
- **An older day**: the reader reads only today's page. Use `scripts/send-digest.sh` with the digest file of that day, as in [digest-sender.md](digest-sender.md); those links go through the entry and its daily limit.

## Reader 7: Rotation

In Notion, open the integration and refresh its secret: the old one stops working at once. Store the new one without printing it, then deploy again so the function reads the new version:

```bash
read -rs NOTION_TOKEN_VALUE
printf '%s' "$NOTION_TOKEN_VALUE" | gcloud secrets versions add "$NOTION_TOKEN_SECRET" --data-file=- --project="$PROJECT_ID"
unset NOTION_TOKEN_VALUE
./pipeline-deploy.sh dev digest-reader
gcloud secrets versions list "$NOTION_TOKEN_SECRET" --project="$PROJECT_ID"
```

Then disable the older versions listed (`gcloud secrets versions disable <version> --secret="$NOTION_TOKEN_SECRET"`). Run Reader 5 to check.

## Reader 8: Removal

```bash
gcloud scheduler jobs delete linkcast-digest-reader-dev --location="$REGION" --project="$PROJECT_ID"
gcloud run services delete linkcast-digest-reader-dev --region="$REGION" --project="$PROJECT_ID"
gcloud secrets delete "$NOTION_TOKEN_SECRET" --project="$PROJECT_ID"
gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/workflows.invoker" --condition=None
gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/datastore.user" --condition=None
gcloud iam service-accounts delete "${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --project="$PROJECT_ID"
./linkcast-ctl.sh reset digest --env dev
```

Then delete the integration in Notion (Settings, Connections, Develop or manage integrations). The digest can still be sent by hand with [digest-sender.md](digest-sender.md).
