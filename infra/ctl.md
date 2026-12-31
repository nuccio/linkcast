# Runbook: the control tool (linkcast-ctl)

`linkcast-ctl start`, `stop` and `status` open and close the two public services of one environment; `linkcast-ctl reset` brings one environment (`dev` or `prod`) back to a clean state, by parts, without touching the other environment, the test episode or the cover; `linkcast-ctl settings show|set` reads and writes the run-time settings in Firestore; `linkcast-ctl user add|limit` creates a user and sets their daily limit; `linkcast-ctl user remove|reopen` [removes a user, or closes and reopens their access](#removing-and-reopening-a-user); `linkcast-ctl welcome publish` writes the template of the welcome episode; `linkcast-ctl watch` follows the links of one environment step by step; `linkcast-ctl truncated` [lists the links whose text is possibly truncated](#possibly-truncated-links); `linkcast-ctl verify` [proves that an environment works](#verifying-an-environment). **The maintainer runs it by hand**, from the checkout on the Mac. Worker sessions run it for `dev` only, as [the workflow document](../docs/maintainer-agent-workflow.md#gcp-access-of-the-sessions) allows; `reset` asks first, and `--env prod`, every `user` command and `welcome` are refused when `AGENT_ROLE` is set.

**Help.** `./linkcast-ctl.sh --help` lists the commands; `./linkcast-ctl.sh reset --help` explains each part of the reset, what it deletes and its safeguards. The help needs no variables and touches nothing.

**Where it runs.** In the owner's own terminal (one where `AGENT_ROLE` is empty), in the checkout, with `uv`, and the Google Cloud SDK (`gcloud`). Load no variable: the tool reads `config/<env>/gcp.env` of the `--env` given, and needs `PROJECT_ID`, `REGION`, `PIPELINE_BUCKET` and `BUCKET_NAME`, for `verify` also `TEST_USER`. `user add` shows the addresses on `UI_DOMAIN` and `FEED_DOMAIN`, where they are set ([ui.md](ui.md#custom-domains-the-maintainer)).

**One login.** Your `gcloud` login is enough (`gcloud auth login`): you need no Application Default Credentials. `start`, `stop` and `status` call `gcloud` and need only `PROJECT_ID` and `REGION`. `reset`, `settings show|set`, `user`, `welcome publish`, `watch`, `truncated` and `verify` ask `gcloud` for a short-lived access token, keep it in memory, renew it when it expires and ignore any application default credentials file; `settings`, `watch` and `truncated` need only `PROJECT_ID`. Without a login they print one line that names `gcloud auth login` and change nothing. Your login lives in your own configuration: `CLOUDSDK_CONFIG` is set in that terminal (item 6 of the owner's set-up in [maintainer-agent-workflow.md](../docs/maintainer-agent-workflow.md#the-owners-own-set-up)). A worker session uses the impersonated credentials of [agents-access.md](agents-access.md) instead.

**The old credentials file.** Earlier versions of the tool needed `application-default` credentials. To remove the file they left, run once in your own terminal, where `CLOUDSDK_CONFIG` is set:

```bash
gcloud auth application-default revoke
```

If the file was created with `gcloud auth login --update-adc`, revoking it may also end the `gcloud` login: then run `gcloud auth login` again.

## Opening and closing the public services

`stop` closes the two public services of one environment, the entry function `linkcast-entry-<env>` and the feed service `linkcast-feed-<env>`, by setting their ingress to `internal`: the podcast app can no longer refresh the feed and `scripts/send-link.sh` gets an error. The web page stays open behind IAP, but it cannot add or retry a link: both go through the entry. `start` sets the ingress back to `all`. `status` shows, for each of the two, open or closed, its URL and the revisions serving traffic. They use `gcloud run services update --ingress=...` and `gcloud run services describe`; they never touch the steps or the workflow, nor the other environment. Cloud Run already scales to zero: this is about the open public addresses, not cost.

A service is **closed** only when its ingress is exactly `internal`. Any other value, or one that cannot be read, counts as open; `reset` uses the same rule.

1. See where the two services are:

   ```bash
   ./linkcast-ctl.sh status --env dev
   ```

   Expected, per service: `linkcast-entry-dev: open (ingress all)` or `closed (ingress internal)`, then its `URL:` and `serving:` lines (revision names and traffic percentages). If gcloud fails, the line says `open (the ingress could not be read: ...)` and the command ends with an error.

2. Close them:

   ```bash
   ./linkcast-ctl.sh stop --env dev
   ```

   It lists the two services and asks you to type the environment name. Type `dev` to close them; anything else prints `Aborted: nothing changed.` Expected: `linkcast-entry-dev: ingress internal` and `linkcast-feed-dev: ingress internal`.

3. Open them again, with no question asked:

   ```bash
   ./linkcast-ctl.sh start --env dev
   ```

   Expected: `linkcast-entry-dev: ingress all` and `linkcast-feed-dev: ingress all`.

For `prod`, use `--env prod` (and type `prod` for `stop`). If gcloud fails on one service, the tool names it, still tries the other one and ends with an error: run `status`, then the same command again.

**Deploys.** Run `start` before a deploy with `./deploy.sh` or with the release trigger: its checks call the public URLs. Neither a deploy nor a Terraform `apply` changes the ingress, so closed services stay closed.

**Check (acceptance run on `dev`).** After `stop`, from outside the project the feed URL and `POST /links` of the entry are refused, and `status` says `closed` for both; after `start`, both answer again.

## Users

`./linkcast-ctl.sh user add <address> --env dev|prod [--service-tokens] [--dry-run]` creates a user, admits the address to the web page and shows their feed address and sending token once: where the page exists, and without `--service-tokens`, in an invitation email in Italian that it also copies to the clipboard with `pbcopy` (#269). The maintainer sends it; the text is in `src/linkcast/invitation_it.txt`. For an active user without access it only gives the access. `./linkcast-ctl.sh user limit <address> <number|default> --env dev|prod` sets or removes their daily limit. Only the maintainer runs them; `user add` needs `PROJECT_ID`, `REGION` and `BUCKET_NAME`, `user limit` only `PROJECT_ID`. `user add` creates the user with the [welcome episode](#the-welcome-episode), whose title links to the service `linkcast-ui-<env>` when it exists; with no template, or when that service cannot be read, it creates nothing. It is the normal way to add a user. Where the page exists, it first grants the address `roles/iap.httpsResourceAccessor` on it, after every check: if that fails, it creates nothing. The address must then be a Google account. With no page (`prod`) it gives no access and says so. `--dry-run` only names the access; [`user remove`](#removing-and-reopening-a-user) takes it away. It refuses a revoked user and names `user reopen`. The commands to copy and what each does are in [users.md](users.md).

## Removing and reopening a user

Run in your own terminal. No deploy and no new role: your `gcloud` login is enough. Type the address when asked.

```bash
printf 'Address: '; read -r OLD_USER; ./linkcast-ctl.sh user remove "$OLD_USER" --env dev --access-only --dry-run
```

```bash
printf 'Address: '; read -r OLD_USER; ./linkcast-ctl.sh user remove "$OLD_USER" --env dev --access-only
```

```bash
printf 'Address: '; read -r OLD_USER; ./linkcast-ctl.sh user remove "$OLD_USER" --env dev --all
```

```bash
printf 'Address: '; read -r OLD_USER; ./linkcast-ctl.sh user reopen "$OLD_USER" --env dev
```

- **Both options** first show the access in IAP, the state of the user and the counts of links, episodes, transcripts, history rows and customized sections. `--dry-run` stops there.
- **`--access-only`** asks you to type the environment. It revokes the user, deletes their token hashes and takes the address out of the page's role. Page, feed and sending token stop at once. Links, episodes and the texts of the sections stay. IAP itself takes a few minutes.
- **`--all`** asks you to type the address, and cannot be undone. It also works after `--access-only`. Once the access is closed it reads the user's links from Firestore and deletes their episodes and transcripts, history rows, link documents, daily counters and duplicate records, the texts of the sections and, last, the entry of the user. It never waits.
- **A link in progress** (unfinished, updated within the last hour) stops `--all` before anything is deleted. History rows written in the last ~30 minutes, which BigQuery cannot delete yet, stop it after the files are deleted. In both cases, run the same command again later.
- **If it stops** (the two cases above, a failure, an interruption), the access stays closed, and it says what is done and what is left: the same command finishes the job.
- **`user reopen`** gives a revoked user the access back and makes them active, with what is still stored, also after a `--all` that stopped. The old tokens do not work: the user regenerates both in "Connections". Giving the access by hand is not enough.
- **Refused:** the maintainer (the user with the service tokens), an address with neither a user nor an access, and a worker session.
- **A group or a domain.** If the address may still get in through one, the command cannot remove that access: it revokes the user, deletes nothing and stops. First remove the group or the domain in IAP, then run the same command again. An access given on the whole project is not seen.
- **An account that never signed in** has no entry: with either option the command removes the access and nothing else, with no email.
- **The email.** A complete removal of a user prints an email in Italian, copied to the clipboard: `src/linkcast/removal_access_it.txt` or `removal_all_it.txt`. You decide whether to send it. There is none where no text is true: an account that never signed in, an environment with no page.
- **The end.** `--access-only` says that the access is closed and nothing was deleted, and lists what stays. `--all` says what was deleted, with the counts taken before the confirmation, and lists the copies and logs that stay. The longest are the audit log of IAP, with the address (400 days), and the history of links deleted from the page, which holds no address and no article and stays with no end. The work files of the pipeline bucket, which hold copies of the texts of the sections, are never touched.

## The welcome episode

A new user starts with one episode (#267). Its template is in `welcome/` of the feed bucket, one per project: the title, the text, the MP3 and the transcript. `./linkcast-ctl.sh welcome publish <file> --env dev [--dry-run]` writes it from a UTF-8 text file, whose first line is the title, with the `TTS_VOICE` of `config/dev/app.env`. It needs `PROJECT_ID` and `BUCKET_NAME`. Running it again replaces the template; the episodes users already have do not change. Keep the file outside the repository.

The command asks for the path of the file. Check it first:

```bash
printf 'Text file: '; read -r WELCOME_TEXT; ./linkcast-ctl.sh welcome publish "$WELCOME_TEXT" --env dev --dry-run
```

```bash
printf 'Text file: '; read -r WELCOME_TEXT; ./linkcast-ctl.sh welcome publish "$WELCOME_TEXT" --env dev
```

`reset` never touches `welcome/`: it deletes only under `<env>/`. `reset all` deletes the welcome episodes of the users with their others, and they do not get them again.

## What each part deletes

| Part | Deletes |
|---|---|
| `limits` | Firestore documents `daily_limits/<env>-*` (the daily counters) and `digest_links/<env>-*` (the links the MCP tool of the entry accepted, #200: one per link and day, so that a URL can be sent again after the reset) |
| `work` | every object under `gs://$PIPELINE_BUCKET/<env>/` |
| `episodes` | every `.mp3` under `gs://$BUCKET_NAME/<env>/` except `test-episode.mp3`, every `.vtt` transcript (#188) directly under `gs://$BUCKET_NAME/<env>/`, also one whose MP3 is already gone, then the Firestore `links` documents with `environment == <env>`; always together, files first. The dry run lists the transcripts on a line of their own |
| `history` | the BigQuery rows of `linkcast.step_runs` with `environment = <env>` |
| `all` | `episodes`, `work`, `history`, `limits`, in this order |

It never deletes the users (Firestore `users`), the cover, `test-episode.mp3`, any object outside `<env>/` (the template in `welcome/` included), or anything of the other environment. Every part is idempotent: after a failure, run the same command again to finish the job. The few `.txt` transcripts published by #182 are not selected: delete them by hand, once.

## Before you start: the entry must be closed (all but `limits`)

`reset work`, `episodes`, `history` and `all` read the ingress of the entry function `linkcast-entry-<env>` with `gcloud run services describe`, and refuse to delete anything unless it is `internal`: while the entry accepts external traffic, a new link could be written during the reset and leave its work files, episode or history rows behind. An ingress that cannot be read counts as open. Close the entry first with `linkcast-ctl stop --env <env>` (see above), and open it again with `linkcast-ctl start --env <env>` when the reset is done. The dry run works while the entry is open and says that a real run would be refused.

`reset limits` needs no `stop` and never reads the ingress (#211). The rule was introduced by #144 for the parts that delete what a link leaves behind. It does not hold for the daily counters: they are only a number the entry increments, so a link accepted during the reset is counted in the fresh counter or not at all (the day's cap restarts, as a reset of the counters means), and no file or document is left behind.

## Reset steps

In your own terminal, from the root of the checkout. The first run of the tool installs the `ctl` dependency group (`google-cloud-firestore`, `google-cloud-bigquery`) in the local environment with `uv`.

1. See what would be deleted, with nothing deleted and no question asked:

   ```bash
   ./linkcast-ctl.sh reset all --env dev --dry-run
   ```

   Expected: per part, the counts and the names of the objects and documents (the first 20, then `... and N more`), never the text of an article; then `Dry run: nothing deleted.`

2. Run it for real:

   ```bash
   ./linkcast-ctl.sh reset all --env dev
   ```

   It prints the same list and asks you to type the environment name. Type `dev` to delete; anything else prints `Aborted: nothing deleted.` Expected: one `<part>: done` line per part.

   One part only: replace `all` with `limits`, `work`, `episodes` or `history`. For `prod`, use `--env prod` and type `prod`.

## The run-time settings

The Firestore document `settings/<env>` holds the run-time settings, which change with no deploy. For now it has one: `rewrite_model`, the Gemini model of the rewrite step (#177; the abstract setting of #159 went with its step, #191). When the document or the field is missing the default `REWRITE_MODEL` of `config/<env>/app.env` applies. Both commands need only `PROJECT_ID` and your `gcloud` login.

1. Show each setting with its value and where it comes from, `(set)` in Firestore or `(default)` of `config/<env>/app.env`:

   ```bash
   ./linkcast-ctl.sh settings show --env dev
   ```

2. Set one. Only known keys are accepted (an unknown key is refused) and the value must be a model id (lowercase letters, digits, dots and dashes); `--dry-run` prints what it would write and stops:

   ```bash
   ./linkcast-ctl.sh settings set rewrite_model <model id> --env dev --dry-run
   ./linkcast-ctl.sh settings set rewrite_model <model id> --env dev
   ```

   The rewrite step reads it on every call, so the next link uses it. A wrong `rewrite_model` fails the episode: the rewrite step has no fallback, so the episode fails (`failed rewrite: rewrite failed: HTTP 404`, or `403`) until you set the right model or delete the field `rewrite_model`.

`reset all` does not delete `settings/<env>`: settings are not data of the episodes. No part of `reset` touches `section_texts`, the texts a user changed in the page. `reset work` deletes the pipeline objects under `<env>/`, so the files `extraction/<link id>.site.txt`, `extraction/<link id>.blocks.json`, `rewrite/<link id>.txt` and `rewrite/<link id>.sections.json` go with them.

## Following an execution

In the Cloud Console graph of `linkcast-episode-<env>` the steps are one loop, so the step an execution is in does not show. `watch` reads the Firestore documents `links/<link id>` with a real-time listener and prints one line at every change: time, link id, `status`, `stage` (the step in progress), `done=<step>` for the step that just finished and `error=<step>: <reason>` when the link failed. It prints no URL, brief, article text, token or secret. It only reads, so it changes nothing in the project and needs only `PROJECT_ID` and your `gcloud` login. If the login expires or cannot be renewed (also with no network, for example when the Mac wakes up), `watch` ends with the line that names `gcloud auth login`: run it again.

Start it before the test, then send the link from another terminal:

```bash
./linkcast-ctl.sh watch --env dev
```

It follows every link created in `dev` after it started, until Ctrl-C. To follow one link, give its id; the command stops by itself when the status is `processed`, `failed` or `rejected`:

```bash
./linkcast-ctl.sh watch --env dev <link id>
```

It does not show the retries and attempts of a step (they are in the BigQuery table `step_runs`).

## Possibly truncated links

Some pages put only a preview in their HTML and load the rest with JavaScript, which LinkCast does not run (#6). When a page declares the length of its article (the JSON-LD `wordCount` or `articleBody`) and the extraction took under 80% of it, the link is marked; the episode is made all the same. To list the marked links:

```bash
./linkcast-ctl.sh truncated --env dev
```

For `prod`, use `--env prod`. It prints the count, then one line per link, oldest first: link id, `<extracted>/<declared> words` and the URL. Open the URL to see whether text is missing: a page may also declare more words than its article has. It only reads, and needs only `PROJECT_ID` and your `gcloud` login.

A link with no mark is not proof that it is whole: a page that declares no length is never marked, and only links extracted since this measure was deployed have it.

## Verifying an environment

`linkcast-ctl verify --env dev|prod` (#278, #357) creates a test user with the address `TEST_USER` and the mark `test_user`, sends one article (PEP 274), checks the episode as a podcast app would, listens to its start and its end, and removes the user and what they produced. It asks nothing, costs as much as one short episode plus under one cent of Speech-to-Text, and takes a few minutes, at most about 25 when runs hang. A worker session runs it in the background, for `dev` only: **only the maintainer runs it for `prod`**. **One run at a time** in an environment: two runs delete each other's user. It does not cover the web page, the custom domains or the podcast app.

Before the first run: `TEST_USER` in `config/<env>/gcp.env`, an address that belongs to nobody, and the Speech-to-Text API, which Terraform enables. `prod` needs no role: the maintainer owns the project. In `dev`, a worker session also needs [the Speech-to-Text role](agents-access.md#speech-to-text-for-verify) and [the grant on `welcome/`](agents-access.md#the-welcome-template-for-verify). Run it from the checkout that was deployed, `origin/main` or, in `dev`, the [deployed branch](agents-access.md#deploying-a-branch):

```bash
./linkcast-ctl.sh verify --env dev
```

For `prod`, use `--env prod`. It prints one progress line per phase, then one line per check, `ok`, `FAILED (reason)` or `not checked (reason)`, and never an address, token, title, text, word heard, project id or service address. It exits with `0` with no `FAILED`, `1` with at least one or when it stops, `2` for a wrong argument or a missing variable.

| Line | `ok` when |
|---|---|
| `User` | the feed lists the welcome episode |
| `Run` | the entry accepts the article and the workflow processes it within 10 minutes |
| `Feed and MP3` | the feed is RSS with both episodes, the sizes of the MP3 agree and a byte range is answered |
| `Duration` | measured and recorded duration differ by at most 2 seconds, and the words per minute are from 100 to 190 |
| `Transcript` | it is WebVTT, its times are in order and it ends where the final pause of the audio starts |
| `Voice` | Speech-to-Text hears in the first and in the last 10 seconds of the MP3 the words of the transcript: for each piece at least 8 words heard, and at least 50% of them at their place, give or take 3 words |
| `Access` | a wrong token, a token of the other kind and an episode of another user are refused |
| `Removal` | both tokens are refused and no user, link, counter or file is left |
| `Logs` | the entry, feed and step services wrote no error during the run (a step's retried `503` does not count) |

`Logs` is `FAILED` only for an error of the run: in the entry, in a request of `verify` (user agent `linkcast-verify`); in a step, when no link of another user was updated since the start. Any other error gives `not checked (may be of other requests: <service>: <n>)`, which leaves the exit code as it is. An error of the feed is always one of these: its requests are not logged, because their address holds the token. A request of `verify` that the feed fails is `FAILED` in its own check.

`not checked` is normal for `Access` when the environment has no episode of another user. For `Logs` it means: [read those errors](#reading-the-errors), and in `prod` before publishing.

On a `FAILED` line:

- `Run` names the step and its reason: look at the logs of that step.
- `Voice` with `Speech-to-Text answered 403`: the API ([Terraform](terraform.md#changing-the-foundations)) or, for a worker session, [the role](agents-access.md#speech-to-text-for-verify) is missing.
- `Voice` with a percentage or a number of words: the audio and the transcript differ at that end. From 45% to 49% the threshold is the likely cause; below 45% it is a fault (#325, section 2).
- `Removal`: the user is still there, marked. Run the command again: it removes what is left, then verifies.
- `Logs` names the service and the number of errors: [read them](#reading-the-errors). If another user deleted a link during the run, an error of its step counts too.
- It stops because the user `TEST_USER` has no mark: that address belongs to a real user. Nothing was changed; use another address.
- It stops because a service is closed: `./linkcast-ctl.sh start --env dev` (or `prod`).

A killed process leaves the marked user: the next run removes it. Change `TEST_USER` only after a run that ended, or the old user stays.

What stays after a run: the runs of the workflow (user id, article address) 90 days, Cloud Logging 30 days, the deleted files in Cloud Storage 7 days, old versions of the Firestore documents 1 hour, and the run history in BigQuery (link ids, times, results) with no end.

### Reading the errors

The errors of the last hour in `prod`; for `dev`, change the two paths:

```bash
(
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  gcloud logging read 'resource.type="cloud_run_revision" AND (severity>=ERROR OR textPayload=~"^(ERROR|Traceback)" OR textPayload:"[ERROR]")' --project "$PROJECT_ID" --freshness=1h --format='table(timestamp, resource.labels.service_name, httpRequest.status, textPayload)'
)
```

Never paste the output on GitHub or in a session.

## The streaming buffer

The workflow writes the history rows with the BigQuery streaming insert. Rows written in the last ~30 minutes are still in the streaming buffer, and BigQuery refuses to delete them. The tool then says so in plain words and stops with an error. Wait and run the same command again: the parts already done find nothing left and pass.

## Checks

After a full reset of `dev`, load the variables for the `gcloud` command below (`set -a; source config/dev/gcp.env; source config/dev/app.env; set +a`). A second dry run shows `0` for every part, and the feed bucket still has `gs://$BUCKET_NAME/dev/test-episode.mp3` and the cover:

```bash
gcloud storage ls "gs://$BUCKET_NAME/dev/"
```
