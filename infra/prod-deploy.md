# Runbook: deploying `prod`

The services of `prod`, from the foundations that Terraform created ([terraform.md](terraform.md)) to an episode in the podcast app (#288). **Only the maintainer runs it**, on the Mac, from their own terminal, logged in with `gcloud` as the owner of the project. Sessions never deploy `prod`.

- [Only the first time](#only-the-first-time)
- [Every release](#every-release)
- [Going back](#going-back)

Paste one block at a time, from `~/Dev/LinkCast`, and compare the result before the next. No block asks you to load variables: our scripts read the files of `--env`, and a raw `gcloud` command loads them inside parentheses, which leave nothing in the window. Never paste an output on GitHub or in a session: it can hold addresses and ids.

## Only the first time

The order matters. The first person who opens the page becomes a user. If that is you before step 8, your user has no service tokens, and `user add --service-tokens` then changes nothing. So **admit nobody to the page by hand**: step 8 admits you.

Before you start: the last `terraform plan` of `prod` said `No changes` ([terraform.md](terraform.md)), `config/prod/gcp.env` exists, and `uv` and `gcloud` are installed.

### 1. Update the checkout

```bash
cd ~/Dev/LinkCast && git switch main && git pull --ff-only && git status --short
```

Expected: `main` is up to date and nothing is listed. If a file is listed, move it out of the checkout: the deploy scripts refuse a tree that is not clean.

### 2. Deploy the feed service

```bash
./gcp-deploy.sh --env prod
```

Type `deploy` (a wrong word asks again; Enter cancels). Expected: `check ok` for each check, and `checks with the feed token skipped: the secret has no enabled version`, because no user exists yet. The cover and the test episode are uploaded. If the build or the deploy fails, the script names the step and keeps a log folder: read it, then run the same command again. A `403` in place of `404` right after the first deploy means that public access has not spread yet: wait two minutes and run it again. Go back: `./linkcast-ctl.sh stop --env prod` closes the service.

### 3. Deploy the pipeline

```bash
./pipeline-deploy.sh --env prod
```

Type `deploy`. Expected: the five step services, the workflow and the entry function; `check ok: linkcast-workflow-prod may call ...` for each step; `linkcast-entry-prod refuses a wrong token (401)`. If it fails, run the same command again: a new project takes a few minutes to know a new service account. Go back: `./linkcast-ctl.sh stop --env prod`.

### 4. Deploy the web page

```bash
./pipeline-deploy.sh --env prod ui-api ui
```

Type `deploy`. Expected: both services refuse a request with no sign-in, `check ok: linkcast-ui-prod may call linkcast-ui-api-prod`, `IAP is off for the frontend` and `check ok: the backend has the address of the page`. The page needs the feed, the entry and the backend: if the script cannot read one, finish steps 2 and 3 first. Nobody can open the page yet.

### 5. Turn on IAP in the console

A click-by-click step, done once: no release repeats it. In [the Google Cloud console](https://console.cloud.google.com/), **first check that the project selector at the top shows the project of `prod`**.

1. Open **Cloud Run**, then the service **`linkcast-ui-prod`** (not `linkcast-ui-api-prod`: IAP goes on the frontend only).
2. Open the tab **Security**. Keep "Require authentication" and "Identity and Access Management (IAM)" selected, and select **Identity Aware Proxy (IAP)**.
3. **Add no principal** in "Edit policy".
4. Save the page with "View diff & redeploy" (or "Redeploy") and wait until "Configuring IAP" completes.
5. Open **Google Auth Platform**, then **Branding**. If it is configured already, change nothing. If not, "Get started": audience External, your address as support and contact, and leave "Application home page" empty. The status "Testing" is fine.
6. Open the **IAP** page, tab "Applications", row `linkcast-ui-prod`, "Settings", and check that there are OAuth credentials. If not, "Custom OAuth", "Auto Generate Credentials", "Save". Without them the page answers `Empty Google Account OAuth client ID(s)/secret(s)`.

Expected: the tab Security shows IAP on. Labels can differ from these. Go back: clear "Identity Aware Proxy (IAP)" and save.

### 6. Let IAP call the page

```bash
./pipeline-deploy.sh --env prod ui
```

Type `deploy`. Expected: `IAP is on for the frontend` and `check ok: IAP may call linkcast-ui-prod`. If it says that it could not let IAP call the page, Google has not created IAP's account yet: wait a few minutes and run the same command again. If it says `IAP is off`, redo step 5.

### 7. Publish the welcome episode

Reuse the welcome text of `dev`. This downloads it outside the repository:

```bash
(
  set -eu
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  gcloud storage cp "gs://$BUCKET_NAME/welcome/welcome.txt" "$HOME/linkcast-welcome.txt" --project "$PROJECT_ID"
)
```

Then publish it to `prod`:

```bash
./linkcast-ctl.sh welcome publish "$HOME/linkcast-welcome.txt" --env prod
```

To write a new text instead, publish a UTF-8 file of yours: the first line is the title, the rest is what the episode says, in Italian.

Expected: `Wrote the welcome episode to ...`. If it fails, run it again. It can be repeated: it replaces the template.

### 8. Create your user

The account that `gcloud` uses must be the Google account that opens the page. This command also admits it to the page.

```bash
./linkcast-ctl.sh user add "$(gcloud config get account)" --env prod --service-tokens
```

Expected: `Created a user of prod:` with your address, then your feed address and your sending token, shown once, then `The service tokens are new versions of ...` and `The address can open the page (linkcast-ui-prod)`. **Save the sending token in your password manager**: the connector and the extension need it. Then clear the window (Cmd+K).

If it says that the user exists already, find out why. This writes nothing:

```bash
./linkcast-ctl.sh user remove "$(gcloud config get account)" --env prod --all --dry-run
```

- **It says `this is the maintainer, who is never removed`:** this step had already worked. Run it no more and go to step 9. If you did not save the sending token, at step 10 open "Connections" and press "Regenerate" for the sending token.
- **It lists what would be deleted:** the page was opened before this step, and the user has no service tokens. Run `./linkcast-ctl.sh user remove "$(gcloud config get account)" --env prod --all`, type your address, then run this step again. If it says that the run history cannot be deleted yet, wait 30 minutes and run the same command.

### 9. Check the feed with your token

No build and no deploy. This copies the feed address and checks it from the clipboard. The token is not printed and is in no process argument:

```bash
(
  set -u
  ./scripts/feed-url.sh --env prod || exit
  base=$(pbpaste); base=${base%/feed.xml}
  check() { printf 'url = "%s/%s"\n%s\n' "$base" "$1" "${2-}" | curl -s -o /dev/null -w "$1: %{http_code} %{content_type}\n" --max-time 60 --config -; }
  check feed.xml
  check episodes/test-episode.mp3 'header = "Range: bytes=0-1023"'
  check linkcast-cover-v1.png
)
```

Expected: `feed.xml: 200`, `episodes/test-episode.mp3: 206` and `linkcast-cover-v1.png: 200 image/png`.

### 10. Open the page

```bash
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  gcloud run services describe linkcast-ui-prod --project "$PROJECT_ID" --region "$REGION" --format='value(status.url)' | tr -d '\n' | pbcopy
)
```

Paste the address in Safari or Chrome and sign in. Expected: the list with the welcome episode. A new IAP setting can take some minutes: if it refuses you, wait and reload. If the sign-in never works, check the OAuth credentials (step 5, point 6).

### 11. Write the address of the entry on the Mac

```bash
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  umask 077
  mkdir -p "$HOME/.config/linkcast"
  gcloud run services describe linkcast-entry-prod --project "$PROJECT_ID" --region "$REGION" --format='value(status.url)' > "$HOME/.config/linkcast/entry-url-prod"
)
```

Expected: no output. If `gcloud` prints an error, run the block again: a failed run leaves an empty file, which the script refuses.

### 12. Write your service token on the Mac

```bash
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  umask 077
  gcloud secrets versions access latest --secret="$API_SECRET_NAME" --project "$PROJECT_ID" > "$HOME/.config/linkcast/api-secret-prod"
  chmod 600 "$HOME/.config/linkcast/api-secret-prod"
)
```

Expected: no output. The value is never shown.

### 13. Send a first article

`watch` shows only the links that arrive after it starts. In a **second** Terminal window:

```bash
cd ~/Dev/LinkCast && ./linkcast-ctl.sh watch --env prod
```

In the first window, with the address of a public article of at least 150 words:

```bash
scripts/send-link.sh --env prod "https://example.com/an-article"
```

Expected: `202 execution=<id>`, and in the second window the link going through the steps to `processed`, within a few minutes. Stop `watch` with Ctrl+C. A step that fails shows its reason: `rewrite failed: HTTP 403` or `404` means a missing role or model; a quota error means the new project has no quota for that model or voice. Report it on an issue, without ids. The daily limit of `prod` is 10.

### 14. Subscribe in Castamatic

```bash
./scripts/feed-url.sh --env prod
```

The address is now in the clipboard. Paste it in Castamatic on the iPhone (add a podcast by address). Do not send it through an app that previews links. Expected: the show "LinkCast Pro" with its cover, the welcome episode and your article, which plays to the end. **This is the acceptance run of #288.**

### 15. Connect the digest

In the page of `prod`, "Connections" has the steps and the address for the connector.

- [ ] In Claude, add a **new** custom connector with that address and your sending token ([digest-connector.md](digest-connector.md) explains each step).
- [ ] Set its tool `send_links` to **Always allow**.
- [ ] Change the digest task so that it uses the new connector.
- [ ] Set the `send_links` of the `dev` connector to **Blocked**, or remove that connector, so that links are not sent twice.

Do not press "Regenerate" in "Connections" once a sender uses the token: it makes a new sending token, and the old one stops everywhere. If you do, set the connector and the extension again.

### 16. Point the Chrome extension to `prod`

The extension holds one environment at a time. Right-click its icon, "Options": paste the address for the extension from the "Connections" of `prod` and your sending token, then "Save" and allow the access ([chrome-extension.md](chrome-extension.md)). Expected: one click on an article adds it to the page of `prod`.

### 17. The bookmark and the iPhone shortcut

Follow [ui.md](ui.md), "The bookmark and the iPhone shortcut", with the address of step 10. The log exclusion for them exists already (Terraform).

## Every release

After a merge to `main`. Nothing of "Only the first time" is repeated: no IAP step.

### 1. The feed service

```bash
cd ~/Dev/LinkCast && ./gcp-deploy.sh --env prod
```

Expected: every check `ok`, and the name of the deployed revision. **Note it**, for "Going back".

### 2. The pipeline

```bash
./pipeline-deploy.sh --env prod
```

Expected: the checks `ok`. A run with no part **skips the web page**: do step 3 too.

### 3. The web page

```bash
./pipeline-deploy.sh --env prod ui-api ui
```

Expected: `IAP is on for the frontend` and every check `ok`. If it says `IAP is off`, do not open the page: redo step 5 of "Only the first time". The page shows the [custom domains](ui.md#custom-domains-the-maintainer) of `config/prod/gcp.env`, where they are set.

### 4. Check

```bash
./linkcast-ctl.sh status --env prod
```

Expected: `entry` and `feed` open, each serving the new revision at 100%. Then send one article as in step 13, and open the page.

## Going back

A service goes back to the **previous** revision only: the registry keeps the last 2 images, so an older revision may not start. To go back further, revert with a PR and release. From the first revision of the entry built from an image, the previous one was built from source: it starts while the repository `cloud-run-source-deploy` exists ([agents-access.md](agents-access.md#leftovers-of-the-source-deploy)). First list the revisions:

```bash
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  printf 'Service: '; read -r SERVICE
  gcloud run revisions list --service "$SERVICE" --project "$PROJECT_ID" --region "$REGION"
)
```

The services are `linkcast-feed-prod`, `linkcast-entry-prod`, `linkcast-step-<step>-prod`, `linkcast-ui-prod` and `linkcast-ui-api-prod`. Then move the traffic:

```bash
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  printf 'Service: '; read -r SERVICE
  printf 'Revision: '; read -r REVISION
  gcloud run services update-traffic "$SERVICE" --to-revisions="$REVISION=100" --project "$PROJECT_ID" --region "$REGION"
)
```

Expected: the revision serves 100% of the traffic. **A later deploy does not move the traffic back.** After the fix is deployed, run this for each service that you moved:

```bash
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  printf 'Service: '; read -r SERVICE
  gcloud run services update-traffic "$SERVICE" --to-latest --project "$PROJECT_ID" --region "$REGION"
)
```

The workflow has no traffic to move: revert the change with a PR, then release.

To close `prod` to the outside at once: `./linkcast-ctl.sh stop --env prod`; `start` opens it again ([ctl.md](ctl.md)). The web page stays behind IAP.
