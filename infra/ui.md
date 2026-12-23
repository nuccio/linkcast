# Runbook: the web page behind IAP

The web page of #15 (design #240) is two Cloud Run services of `dev`: `linkcast-ui-dev` serves the page behind [Identity-Aware Proxy](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run) (IAP), `linkcast-ui-api-dev` is private and does the work. The accounts are `UI_SA` and `UI_API_SA` of `config/dev.env`. Each section says who runs it. Every command of the maintainer runs from the owner's terminal, at the root of the checkout on `main`, after:

```bash
set -a; source gcp.env; source config/dev.env; set +a
```

## Round 1: the maintainer, after the merge

Enable IAP and create the two accounts:

```bash
gcloud services enable iap.googleapis.com --project "$PROJECT_ID"
gcloud iam service-accounts create "$UI_SA" --project "$PROJECT_ID" --display-name="LinkCast UI (dev)"
gcloud iam service-accounts create "$UI_API_SA" --project "$PROJECT_ID" --display-name="LinkCast UI backend (dev)"
```

The roles of the backend: Firestore, the files of `dev/` in the two buckets, and the API secret, which holds the maintainer's sending service token. The frontend has no role on the project.

**The page is the maintainer's only (#260)**: it shows their links and their daily limit, whoever opens it. **Until #262 no other account gets access in IAP.**

```bash
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/datastore.user --condition=None
gcloud storage buckets add-iam-policy-binding "gs://${PIPELINE_BUCKET}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectUser --condition="title=linkcast-ui-dev-folder,expression=resource.type == 'storage.googleapis.com/Bucket' || resource.name.startsWith('projects/_/buckets/${PIPELINE_BUCKET}/objects/dev/')"
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectUser --condition="title=linkcast-ui-dev-folder,expression=resource.name.startsWith('projects/_/buckets/${BUCKET_NAME}/objects/dev/')"
gcloud secrets add-iam-policy-binding "$API_SECRET_NAME" --project "$PROJECT_ID" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/secretmanager.secretAccessor
```

Let the worker sessions deploy with the two accounts ([agents-access.md](agents-access.md)):

```bash
for sa in "$UI_SA" "$UI_API_SA"; do
  gcloud iam service-accounts add-iam-policy-binding "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/iam.serviceAccountUser
done
```

Then give the go-ahead for the first deploy.

## First deploy: a worker session

It creates the two services, so the session waits for the go-ahead. From a clean checkout at `origin/main`:

```bash
./pipeline-deploy.sh dev workflow entry step:extraction step:feed ui-api ui
```

Expected: both services exist, and the script reports that each refuses a request with no sign-in. Later deploys name the parts that changed, for example `./pipeline-deploy.sh dev ui-api ui`. The script never turns IAP on or off and sets no access policy in agents' mode.

## Round 2: the maintainer

1. Let the frontend, and nothing else, call the backend:

   ```bash
   gcloud run services add-iam-policy-binding linkcast-ui-api-dev --region="$REGION" --project "$PROJECT_ID" --member="serviceAccount:${UI_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/run.invoker
   ```

2. Turn on IAP **in the console**: `gcloud` cannot create the OAuth client of a project without an organization. One page at a time:

   1. **Cloud Run, service `linkcast-ui-dev`, tab "Security".** The names of the two services look alike: IAP goes on the frontend only. On `linkcast-ui-api-dev` it would refuse the calls of the frontend. Keep "Require authentication" and "Identity and Access Management (IAM)" selected, and select "Identity Aware Proxy (IAP)".
   2. **"Edit policy", on the same tab.** The panel holds only who may enter. Add your account as principal, leave the access levels empty, "Save". This is the same grant as the `roles/iap.httpsResourceAccessor` command after this list: one of the two is enough.
   3. **Back on the tab "Security".** The panel does not turn IAP on. Save the page with "View diff & redeploy" (or "Redeploy") and wait until "Configuring IAP" completes.
   4. **Google Auth Platform, "Branding".** If it is not configured, "Get started": audience External, your address as support and contact. Leave "Application home page" empty: filling it makes the console ask for an authorized domain. The status "Testing" is fine and needs no verification.
   5. **IAP page, tab "Applications": only if the sign-in does not work or no OAuth client exists.** The console may create the client by itself when IAP is turned on. Otherwise, in the row `linkcast-ui-dev`: "More options", "Settings", "Custom OAuth", "Auto Generate Credentials", "Save". There is no client id or secret to copy. The labels come from [Google's page](https://docs.cloud.google.com/iap/docs/custom-oauth-configuration) and may differ.

3. Let IAP call the page (safe to repeat) and admit only your account. The active `gcloud` account must be the one that opens the page:

   ```bash
   PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
   gcloud run services add-iam-policy-binding linkcast-ui-dev --region="$REGION" --project "$PROJECT_ID" --member="serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com" --role=roles/run.invoker
   gcloud iap web add-iam-policy-binding --project "$PROJECT_ID" --region="$REGION" --resource-type=cloud-run --service=linkcast-ui-dev --member="user:$(gcloud config get account)" --role=roles/iap.httpsResourceAccessor
   ```

4. Check that IAP is on and that only your account is admitted, then print the address (for your terminal only, never for GitHub):

   ```bash
   gcloud run services describe linkcast-ui-dev --region="$REGION" --project "$PROJECT_ID" | grep -i "iap enabled"
   gcloud iap web get-iam-policy --project "$PROJECT_ID" --region="$REGION" --resource-type=cloud-run --service=linkcast-ui-dev
   gcloud run services describe linkcast-ui-dev --region="$REGION" --project "$PROJECT_ID" --format='value(status.url)'
   ```

5. Check that IAP is off on the backend. Expected: no output.

   ```bash
   gcloud run services describe linkcast-ui-api-dev --region="$REGION" --project "$PROJECT_ID" | grep -i "iap enabled"
   ```

   If it was turned on there by mistake: Cloud Run, `linkcast-ui-api-dev`, tab "Security", clear "Identity Aware Proxy (IAP)" and save as in step 2. Then remove the access given there, with this command or from the IAP page of the console, row `linkcast-ui-api-dev`:

   ```bash
   gcloud iap web remove-iam-policy-binding --project "$PROJECT_ID" --region="$REGION" --resource-type=cloud-run --service=linkcast-ui-api-dev --member="user:$(gcloud config get account)" --role=roles/iap.httpsResourceAccessor
   ```

6. Open the address with your account. In a private window, check that another Google account is refused.

## The bookmark and the iPhone shortcut: the maintainer

A bookmark in Safari on the Mac, or a shortcut on the iPhone, opens the page in a new tab with the address of the article being read already in the field (#253). Nothing is added until you press "Add link". Neither holds a token: IAP asks for the sign-in when it is needed.

1. Before the deploy of `ui` that reads the address, add the Logging exclusion `linkcast-ui-address` ([setup.md, step 3](setup.md#addresses-sent-to-the-web-page)). Without it, the request log keeps the addresses of the articles.
2. Replace `<ADDRESS>` in this text with the address of the page (step 4 of "Round 2"), without `https://` and without a final `/`. Keep the result out of GitHub.

   ```text
   javascript:void(window.open('https://<ADDRESS>/?url='+encodeURIComponent(location.href),'_blank','noreferrer'))
   ```

3. In Safari on the Mac, add any page to the bookmarks. In "Bookmarks", "Edit Bookmarks", rename it "LinkCast" and replace its address with the text.

### On the iPhone

The bookmark did not work on the iPhone in the real run; the cause was not established. Use a shortcut in the Share menu instead. These steps have not been tried yet, and the labels may differ. The Logging exclusion of step 1 covers the shortcut too.

1. In the Shortcuts app, create a shortcut named "LinkCast". In its details, turn on **Show in Share Sheet** and accept only **URLs** as input.
2. Add the action **URL Encode**, with **Shortcut Input** as its input.
3. Add the action **Open URLs**, with this text followed at once by the variable **URL Encoded Text**. Replace `<ADDRESS>` as for the bookmark.

   ```text
   https://<ADDRESS>/?url=
   ```

4. In Safari, open an article and choose Share, then "LinkCast".

### If something is wrong

If the field is empty, the address was not an `http` or `https` one. A very long address (about 4,000 characters once encoded) is refused with an error: paste it by hand.

## Real run

- [ ] The maintainer: add a link from the page, see it become processed, listen to it and seek, find the episode in the feed, delete it, check that it is gone from the list and from the feed, then retry a link that failed.
- [ ] The maintainer: use the bookmark on the Mac and the shortcut on the iPhone, on an ordinary article, on a GitHub page and on an address with parameters, once signed in and once signed out. The whole address is in the field, and nothing is added before "Add link".
- [ ] A worker session deploys `ui` again and checks that the script reports IAP on. If that deploy is refused, the maintainer deploys `ui` until this is settled.
- [ ] A worker session reads the logs of the two services and checks that they hold no URL, title or article text. For the bookmark and the shortcut, it searches the request log of the frontend for the host of a test article, also after a sign-in.

## What to expect

- A link processed before #15 shows its URL instead of the title, and no duration. This is not an error. A link that failed at a step that no longer exists is deleted by hand.
- The list stays on the page named in its address, also after a deletion or a reload. A link in progress is at the top of every page; once it has finished, it is on page 1 with the newest ones.
- The retry of a link extracted before #177 fails while its old extraction file exists: delete the link and add it again.
- A retry uses the results of the steps that finished. After a fix to an earlier step, delete the link and add it again.
- While `linkcast-ctl stop` keeps the entry closed, adding and retrying give the temporary error.

## Rollback: the maintainer

The pipeline works without the page. Delete the bookmark and the shortcut, remove the services, the grants, then the accounts:

```bash
gcloud run services delete linkcast-ui-dev --region="$REGION" --project "$PROJECT_ID"
gcloud run services delete linkcast-ui-api-dev --region="$REGION" --project "$PROJECT_ID"
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/datastore.user --condition=None
gcloud storage buckets remove-iam-policy-binding "gs://${PIPELINE_BUCKET}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectUser --all
gcloud storage buckets remove-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectUser --all
gcloud secrets remove-iam-policy-binding "$API_SECRET_NAME" --project "$PROJECT_ID" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/secretmanager.secretAccessor
for sa in "$UI_SA" "$UI_API_SA"; do
  gcloud iam service-accounts delete "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID"
done
```

Last, delete the Logging exclusion `linkcast-ui-address` from the `_Default` sink, in the console.
