# Runbook: deploying `prod`

The services of `prod`, from the foundations that Terraform created ([terraform.md](terraform.md)) to an episode in the podcast app (#288). Terraform owns their settings, `deploy.sh` puts the code in ([who owns what](terraform.md#who-owns-what)). **Only the maintainer runs it**, on the Mac, from their own terminal, logged in with `gcloud` as the owner of the project. Sessions never deploy `prod`.

- [Only the first time](#only-the-first-time)
- [Every release](#every-release)
- [Going back](#going-back)
- [Leftovers of the source deploy](#leftovers-of-the-source-deploy)

Paste one block at a time, from `~/Dev/LinkCast`, and compare the result before the next. No block asks you to load variables: our scripts read the files of `--env`, and a raw `gcloud` command loads them inside parentheses, which leave nothing in the window. Never paste an output on GitHub or in a session: it can hold addresses and ids.

## Only the first time

The order matters. The first person who opens the page becomes a user. If that is you before step 6, your user has no service tokens, and `user add --service-tokens` then changes nothing. So **admit nobody to the page by hand**: step 6 admits you.

Before you start: the last `terraform plan` of `prod` said `No changes` ([terraform.md](terraform.md)), `config/prod/gcp.env` exists, and `uv` and `gcloud` are installed.

### 1. Update the checkout

```bash
cd ~/Dev/LinkCast && git switch main && git pull --ff-only && git status --short
```

Expected: `main` is up to date and nothing is listed. If a file is listed, move it out of the checkout: `terraform.sh apply` and `deploy.sh` refuse a tree that is not clean.

### 2. Create the services

A new project has nothing to import: first remove `infra/terraform/services-prod/imports.tf` with a PR, which also changes its test.

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env prod services apply
```

Read the plan, then type `prod`. Expected: only additions, the 9 services with a sample image, the workflow and who may call each. If it stops because the account of IAP (`gcp-sa-iap`) does not exist, turn IAP on for `linkcast-ui-prod` in the console (step 4), then run the block again. Go back: `./linkcast-ctl.sh stop --env prod` closes the two public services.

### 3. Deploy the code

```bash
cd ~/Dev/LinkCast && ./deploy.sh --env prod
```

Type `deploy` (a wrong word asks again; Enter cancels). Expected: `check ok` for each check, and `checks with the feed token skipped: the secret has no enabled version`, because no user exists yet. The cover and the test episode are uploaded. If it fails, it names the step and keeps a log folder: read it, then run the same command again. Right after the first apply, a check can fail because public access or a new account has not spread yet: wait two minutes. Go back: `./linkcast-ctl.sh stop --env prod`.

### 4. Make the OAuth client of IAP

A click-by-click step, done once: no release repeats it. Terraform turned IAP on. In [the Google Cloud console](https://console.cloud.google.com/), **first check that the project selector at the top shows the project of `prod`**.

1. Open **Cloud Run**, the service **`linkcast-ui-prod`** (not `linkcast-ui-api-prod`: IAP goes on the frontend only), tab **Security**. "Identity Aware Proxy (IAP)" is selected. If it is not, select it and redeploy.
2. **Add no principal** in "Edit policy".
3. Open **Google Auth Platform**, then **Branding**. If it is configured already, change nothing. If not, "Get started": audience External, your address as support and contact, and leave "Application home page" empty. The status "Testing" is fine.
4. Open the **IAP** page, tab "Applications", row `linkcast-ui-prod`, "Settings", and check that there are OAuth credentials. If not, "Custom OAuth", "Auto Generate Credentials", "Save". Without them the page answers `Empty Google Account OAuth client ID(s)/secret(s)`.

Labels can differ from these. Nobody can open the page yet.

### 5. Publish the welcome episode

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

### 6. Create your user

The account that `gcloud` uses must be the Google account that opens the page. This command also admits it to the page.

```bash
./linkcast-ctl.sh user add "$(gcloud config get account)" --env prod --service-tokens
```

Expected: `Created a user of prod:` with your address, then your feed address and your sending token, shown once, then `The service tokens are new versions of ...` and `The address can open the page (linkcast-ui-prod)`. **Save the sending token in your password manager**: the connector and the extension need it. Then clear the window (Cmd+K).

If it says that the user exists already, find out why. This writes nothing:

```bash
./linkcast-ctl.sh user remove "$(gcloud config get account)" --env prod --all --dry-run
```

- **It says `this is the maintainer, who is never removed`:** this step had already worked. Run it no more and go to step 7. If you did not save the sending token, at step 8 open "Connections" and press "Regenerate" for the sending token.
- **It lists what would be deleted:** the page was opened before this step, and the user has no service tokens. Run `./linkcast-ctl.sh user remove "$(gcloud config get account)" --env prod --all`, type your address, then run this step again. If it says that the run history cannot be deleted yet, wait 30 minutes and run the same command.

### 7. Check the feed with your token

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

### 8. Open the page

```bash
(
  set -eu
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  gcloud run services describe linkcast-ui-prod --project "$PROJECT_ID" --region "$REGION" --format='value(status.url)' | tr -d '\n' | pbcopy
)
```

Paste the address in Safari or Chrome and sign in. Expected: the list with the welcome episode. A new IAP setting can take some minutes: if it refuses you, wait and reload. If the sign-in never works, check the OAuth credentials (step 4, point 4).

### 9. Write the address of the entry on the Mac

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

### 10. Write your service token on the Mac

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

### 11. Send a first article

`watch` shows only the links that arrive after it starts. In a **second** Terminal window:

```bash
cd ~/Dev/LinkCast && ./linkcast-ctl.sh watch --env prod
```

In the first window, with the address of a public article of at least 150 words:

```bash
scripts/send-link.sh --env prod "https://example.com/an-article"
```

Expected: `202 execution=<id>`, and in the second window the link going through the steps to `processed`, within a few minutes. Stop `watch` with Ctrl+C. A step that fails shows its reason: `rewrite failed: HTTP 403` or `404` means a missing role or model; a quota error means the new project has no quota for that model or voice. Report it on an issue, without ids. The daily limit of `prod` is 10.

### 12. Subscribe in Castamatic

```bash
./scripts/feed-url.sh --env prod
```

The address is now in the clipboard. Paste it in Castamatic on the iPhone (add a podcast by address). Do not send it through an app that previews links. Expected: the show "LinkCast Pro" with its cover, the welcome episode and your article, which plays to the end. **This is the acceptance run of #288.**

### 13. Connect the digest

In the page of `prod`, "Connections" has the steps and the address for the connector.

- [ ] In Claude, add a **new** custom connector with that address and your sending token ([digest-connector.md](digest-connector.md) explains each step).
- [ ] Set its tool `send_links` to **Always allow**.
- [ ] Change the digest task so that it uses the new connector.
- [ ] Set the `send_links` of the `dev` connector to **Blocked**, or remove that connector, so that links are not sent twice.

Do not press "Regenerate" in "Connections" once a sender uses the token: it makes a new sending token, and the old one stops everywhere. If you do, set the connector and the extension again.

### 14. Point the Chrome extension to `prod`

The extension holds one environment at a time. Right-click its icon, "Options": paste the address for the extension from the "Connections" of `prod` and your sending token, then "Save" and allow the access ([chrome-extension.md](chrome-extension.md)). Expected: one click on an article adds it to the page of `prod`.

### 15. The bookmark and the iPhone shortcut

Follow [ui.md](ui.md), "The bookmark and the iPhone shortcut", with the address of step 8. The log exclusion for them exists already (Terraform).

## Every release

After a merge to `main`. Nothing of "Only the first time" is repeated. A release is always complete: every service and the workflow, from one commit. Closed services stay closed, and the checks fail on them: run `./linkcast-ctl.sh start --env prod` first.

### 1. The settings

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
./terraform.sh --env prod services plan
```

Expected: `No changes`, or changes already applied and verified in `dev`. Then apply them; anything else, stop.

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env prod services apply
```

A change of the foundations goes as in [terraform.md](terraform.md#changing-the-foundations). A custom domain is a line of `config/prod/gcp.env`: it reaches the services here ([ui.md](ui.md#custom-domains-the-maintainer)).

### 2. The code

```bash
cd ~/Dev/LinkCast && ./deploy.sh --env prod
```

Type `deploy`. Expected: `check ok` for every check, the image tag, and at the end a line `Release: <link>`.

### 3. Check

```bash
cd ~/Dev/LinkCast && ./linkcast-ctl.sh status --env prod
```

Expected: `entry` and `feed` open, each serving its new revision at 100%. Then [verify](ctl.md#verifying-an-environment), which needs `TEST_USER` in `config/prod/gcp.env`:

```bash
cd ~/Dev/LinkCast && ./linkcast-ctl.sh verify --env prod
```

Expected: every line `ok`; `Access` can be `not checked` when `prod` has no episode of another user. If `Logs` is `not checked`, read those errors before publishing. `verify` covers neither the page, nor the custom domains, nor the app: open the page and refresh the feed in Castamatic.

### 4. Publish

Open the printed link, press "Generate release notes", then "Publish release". This creates the tag `prod-<date>`. **If step 2 or 3 failed, or `verify` printed any `FAILED` line, create no tag** and [go back](#going-back). One exception: after a `FAILED` `Removal` alone, [run `verify` again](ctl.md#verifying-an-environment) first.

## Going back

To an earlier release, code and workflow together. List the tags:

```bash
cd ~/Dev/LinkCast && git ls-remote --tags origin 'prod-*'
```

Then:

```bash
cd ~/Dev/LinkCast
printf 'Tag: '; read -r TAG; ./deploy.sh --env prod --tag "$TAG"
```

Then run `verify` again, from `main`, because an older tag may not have the command:

```bash
cd ~/Dev/LinkCast && git switch main && ./linkcast-ctl.sh verify --env prod
```

The last 10 images of each name are kept; an older release is built again. If the settings changed after the tag, the script lists the files and asks you to type `applied`, which says that the settings of the tag are in place. To apply them first, in another window:

```bash
cd ~/Dev/LinkCast
printf 'Tag: '; read -r TAG; git fetch origin "refs/tags/$TAG" && git switch --detach FETCH_HEAD && ./terraform.sh --env prod services apply
git switch main
```

A tag made before #350 has no Terraform code for the services. The settings were the same then: type `applied`, unless one changed since (revert it with a PR and apply first).

Going back does not undo changes to the data. Before the first tag exists, move the traffic as in [terraform.md](terraform.md#prod-import-the-services-once).

To close `prod` to the outside at once: `./linkcast-ctl.sh stop --env prod`; `start` opens it again ([ctl.md](ctl.md)). The web page stays behind IAP.

## If the cleanup fails

`deploy.sh` could not delete a Cloud Build bucket. A command for a bucket that does not exist prints an error, which is fine. Expected at the end: nothing listed.

```bash
(
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
  gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_ID:?}_cloudbuild"
  gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_ID:?}_${REGION:?}_cloudbuild"
  gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${NUMBER:?}-${REGION:?}-cloudbuild-logs"
  gcloud storage ls --project "$PROJECT_ID" | grep cloudbuild
)
```

## Changing the cover

A new cover gets a new name. Upload it under the next number:

```bash
(
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  printf 'New cover name: '; read -r NEW_COVER
  gcloud storage cp assets/cover-art/linkcast-cover-3000.png "gs://$BUCKET_NAME/prod/$NEW_COVER" --project "$PROJECT_ID"
)
```

Then change `COVER_FILE` in `config/prod/app.env` with a PR, and apply it with the next release ([step 1](#1-the-settings)). To go back, the same with the old name.

## Leftovers of the source deploy

Optional. Before #341 the entry was deployed from source, which used the repository `cloud-run-source-deploy` and the bucket `run-sources-…`. Remove them only after a second deploy of the entry from an image: until then, going back needs the old image. It cannot be undone.

```bash
(
  set -e
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  gcloud storage rm --recursive "gs://run-sources-${PROJECT_ID}-${REGION}" --project "$PROJECT_ID"
  gcloud artifacts repositories delete cloud-run-source-deploy --location="$REGION" --project "$PROJECT_ID"
)
```
