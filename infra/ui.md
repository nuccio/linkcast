# Runbook: the web page behind IAP

The web page of #15 (design #240) is two Cloud Run services of `dev`: `linkcast-ui-dev` serves the page behind [Identity-Aware Proxy](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run) (IAP), `linkcast-ui-api-dev` is private and does the work. Each user sees and changes only their own links, and creates their user, with a [welcome episode](#rollout-of-267), at the first sign-in (#262, #267): the backend checks the identity that IAP signs. The accounts are `UI_SA` and `UI_API_SA` of `config/dev.env`. Each section says who runs it. Every command of the maintainer runs from the owner's terminal, at the root of the checkout on `main`, after:

```bash
set -a; source gcp.env; source config/dev.env; set +a
```

## Round 1: the maintainer, after the merge

Enable IAP and the Cloud Resource Manager API, which `gcloud iap web` needs, and create the two accounts:

```bash
gcloud services enable iap.googleapis.com cloudresourcemanager.googleapis.com --project "$PROJECT_ID"
gcloud iam service-accounts create "$UI_SA" --project "$PROJECT_ID" --display-name="LinkCast UI (dev)"
gcloud iam service-accounts create "$UI_API_SA" --project "$PROJECT_ID" --display-name="LinkCast UI backend (dev)"
```

The roles of the backend: Firestore, the files of `dev/` in the two buckets and, to read only, the template in `welcome/` of the feed bucket. It reads no secret. The frontend has no role on the project. An account that IAP admits gets its own list, feed and tokens, and can use up to the daily limit at your cost. `linkcast-ctl user add` admits an account, creates its user and prepares their invitation email ([users.md](users.md), "A new user"); for a user without access it only admits them. `linkcast-ctl user remove` takes the access away ([ctl.md](ctl.md#removing-and-reopening-a-user)).

```bash
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/datastore.user --condition=None
gcloud storage buckets add-iam-policy-binding "gs://${PIPELINE_BUCKET}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectUser --condition="title=linkcast-ui-dev-folder,expression=resource.type == 'storage.googleapis.com/Bucket' || resource.name.startsWith('projects/_/buckets/${PIPELINE_BUCKET}/objects/dev/')"
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectUser --condition="title=linkcast-ui-dev-folder,expression=resource.name.startsWith('projects/_/buckets/${BUCKET_NAME}/objects/dev/')"
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectViewer --condition="title=linkcast-ui-welcome-folder,expression=resource.name.startsWith('projects/_/buckets/${BUCKET_NAME}/objects/welcome/')"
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

Expected: both services exist, and the script reports that each refuses a request with no sign-in. The page shows the addresses of `linkcast-feed-dev` and `linkcast-entry-dev`, so both are deployed first. Later deploys name the parts that changed, for example `./pipeline-deploy.sh dev ui-api ui`. The backend reads the address of the page at its deploy, for the link of the welcome episode: after the first deploy, run `./pipeline-deploy.sh dev ui-api` once more. The script never turns IAP on or off and sets no access policy in agents' mode.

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

## Rollout of #262

One time. **M** is the maintainer in their own terminal, **W** a worker session in agents' mode.

Before the merge, M confirms two things, which GitHub does not record: the rollout of #260 is finished ([users.md](users.md), blocks A to D), and only your account is admitted in IAP (block A).

| Step | Who | What | Check |
|---|---|---|---|
| 1. Merge, update `main` | M | on GitHub | CI is green; nothing is deployed |
| 2. Deploy | W | `./pipeline-deploy.sh dev entry ui-api ui` | the script ends without errors and says that IAP is on |
| 3. Check with your account | M | open the page, add a link, send one with the extension | the list of before, with no welcome; both links arrive |
| 4. Service token for the scripts, once | M | [block B](#block-b-the-service-token) | `scripts/send-link.sh` sends a link |
| 5. Access for a second account, real run | M | [users.md](users.md#the-access-alone), "The access alone", then [the real run](#real-run-of-262) | the checks of the real run |
| 6. Logs | W | read the logs since step 2 | no address, no token: counts only |
| 7. Remove the role | M | [block D](#block-d-remove-the-role) | the page still opens and adds a link |

- No moment shows one user's links to another: only you are admitted until step 5. During step 2 the page may say for some minutes that the list is not available: old and new parts do not understand each other, and they refuse.
- The feed service and the workflow do not change and are not deployed.
- **If step 3 opens on the welcome**, your entry in `users` has another address than the one IAP gives. Stop there: the old entry is intact.
- **The second account must have no entry in `users`.** The one used in block C of #260 has one, so it would open on the list. Use another account.

### Before block A: the API

`gcloud iap web` needs the Cloud Resource Manager API. On a project set up before this change, enable it once. It is safe to repeat.

```bash
gcloud services enable cloudresourcemanager.googleapis.com --project "$PROJECT_ID"
```

### Block A: who is admitted

```bash
gcloud iap web get-iam-policy --project "$PROJECT_ID" --region="$REGION" --resource-type=cloud-run --service=linkcast-ui-dev
```

### Block B: the service token

The file of `send-link.sh` and `send-digest.sh` gets the sending service token, so that a regeneration in "Connections" leaves the scripts working:

```bash
( umask 077; gcloud secrets versions access latest --secret="$API_SECRET_NAME" --project "$PROJECT_ID" > "$HOME/.config/linkcast/api-secret-dev" )
```

### Block D: remove the role

```bash
gcloud secrets remove-iam-policy-binding "$API_SECRET_NAME" --project "$PROJECT_ID" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/secretmanager.secretAccessor
```

### Going back

If a deploy fails, fix it and deploy again: the page stays closed meanwhile, and the feed and the tools keep working. To return to the old code:

1. **First, M removes the access of every other account.** The old page shows your links to whoever enters.

   ```bash
   printf 'Address: '; read -r OLD_USER; gcloud iap web remove-iam-policy-binding --project "$PROJECT_ID" --region="$REGION" --resource-type=cloud-run --service=linkcast-ui-dev --member="user:$OLD_USER" --role=roles/iap.httpsResourceAccessor
   ```

2. Only if step 7 was done, M gives the role back:

   ```bash
   gcloud secrets add-iam-policy-binding "$API_SECRET_NAME" --project "$PROJECT_ID" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/secretmanager.secretAccessor
   ```

3. Revert the PR, then W runs `./pipeline-deploy.sh dev entry ui-api ui`.

Users created meanwhile stay, and their tokens keep working.

## Rollout of #267

A new user starts with a welcome episode. One time, after the merge, in this order. With the backend deployed first, a first sign-in shows the temporary error. **M** is the maintainer in their own terminal, **W** a worker session.

| Step | Who | What | Check |
|---|---|---|---|
| 1. Role of `UI_API_SA` | M | [the command below](#the-role-on-welcome) | the policy of the feed bucket lists it, with its condition |
| 2. Template | M | [publish it](ctl.md#the-welcome-episode) | the command names `welcome/` and the duration |
| 3. Deploy | W | `./pipeline-deploy.sh dev ui-api` | the script ends without errors |
| 4. Real run | M | [below](#real-run-of-267) | the checks of the real run |

### The role on `welcome/`

```bash
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectViewer --condition="title=linkcast-ui-welcome-folder,expression=resource.name.startsWith('projects/_/buckets/${BUCKET_NAME}/objects/welcome/')"
```

### Going back from #267

Revert the PR, then W runs `./pipeline-deploy.sh dev ui-api`. The episodes already created stay, as any other. Then M removes the role:

```bash
gcloud storage buckets remove-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectViewer --all
```

### Real run of #267

- [ ] Publish the template.
- [ ] Sign in to the page with an account never used in LinkCast, and subscribe with Apple Podcasts before sending any link.
- [ ] The episode is there: hear it. Its title and notes link to the page.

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

## Real run of #262

- [ ] Your account: the list and the feed are those of before, and the extension still sends.
- [ ] A second Google account, never used in LinkCast: sign in, then set up the podcast app, the extension and the connector following only the page. Note every step that does not match the screens.
- [ ] Add a link from the page, one with the extension and one from Claude. The three episodes are only in the feed of the second account.
- [ ] With the second account only, regenerate the two values. The old feed address and the old sending token are refused; the other values, the episodes and the links stay.
- [ ] Reload "Connections" and go back to it, in Safari on the Mac and on the iPhone too: no value is shown again.

## Real run

- [ ] The maintainer: add a link from the page, see it become processed, listen to it and seek, find the episode in the feed, delete it, check that it is gone from the list and from the feed, then retry a link that failed.
- [ ] The maintainer: use the bookmark on the Mac and the shortcut on the iPhone, on an ordinary article, on a GitHub page and on an address with parameters, once signed in and once signed out. The whole address is in the field, and nothing is added before "Add link".
- [ ] A worker session deploys `ui` again and checks that the script reports IAP on. If that deploy is refused, the maintainer deploys `ui` until this is settled.
- [ ] A worker session reads the logs of the two services and checks that they hold no URL, title or article text. For the bookmark and the shortcut, it searches the request log of the frontend for the host of a test article, also after a sign-in.

## What to expect

- A first sign-in from the bookmark opens "Connections" and loses the address of the article: use the bookmark again.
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
gcloud storage buckets remove-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectViewer --all
for sa in "$UI_SA" "$UI_API_SA"; do
  gcloud iam service-accounts delete "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID"
done
```

Last, delete the Logging exclusion `linkcast-ui-address` from the `_Default` sink, in the console.
