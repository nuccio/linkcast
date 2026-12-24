# Runbook: users and their tokens

Every link has a user, and each feed holds only the links of its user (#260). A user is a document of the Firestore collection `users`, with the hashes of their tokens. **The maintainer runs this runbook by hand.** A worker session does only the steps marked **W**, in agents' mode ([agents-access.md](agents-access.md)). `linkcast-ctl user` is refused to sessions.

Every command runs from the root of the checkout on `main`, after:

```bash
set -a; source gcp.env; source config/dev.env; set +a
```

## Tokens

| Token | Who has it | Where it opens |
|---|---|---|
| feed token | each user | their feed, in the address |
| sending token | each user | the entry: `/links`, `/retry`, `/mcp` |
| two service tokens | the maintainer only | the same user; the values of the secrets `FEED_TOKEN_SECRET` and `API_SECRET_NAME` |

A feed token never sends links, and a sending token never reads a feed. Firestore holds only hashes: a value that is lost cannot be read again.

## A new user

The address must be their Google account, where the environment has the web page (`dev`). Type it when asked:

```bash
printf 'Address: '; read -r NEW_USER; ./linkcast-ctl.sh user add "$NEW_USER" --env dev
```

The command admits the address to the page in IAP, then creates the user. It prints an invitation email in Italian, with the address of the page, the feed address and the sending token, and copies it to the clipboard (#269). Paste it in your mail and send it to that address. The values are shown once, and LinkCast sends nothing. Nothing else is needed by hand for a new user: no `gcloud` command, no role, no deploy.

With no page (`prod`) it gives no access and no email, and prints the two values: give them to the user by a private channel. It does the same with `--service-tokens`, where it gives the access. The access needs one API, [enabled once](ui.md#before-block-a-the-api). `--dry-run` only checks. If it fails, run it again; a message says when the address can already open the page. The user works at once, with no deploy, and their feed holds the welcome episode (#267): [publish its template](ctl.md#the-welcome-episode) first, or the command creates nothing. Its title links to the page of the environment, when there is one. Users created before #267 get none.

From then on the account can use up to `DAILY_EPISODE_LIMIT` links a day, at your cost: see [The limit of a user](#the-limit-of-a-user).

### A user that exists

To open the page to a user who is already there, run the same command. For an active user without access it gives the access and changes nothing else, with no email: the values cannot be read again. With the access it changes nothing. It refuses a revoked user, naming `user reopen`, and `--service-tokens` for any user that exists.

### The access alone

The alternative: admit the account and create nothing. Type the address when asked, then send them the address of the page:

```bash
printf 'Address: '; read -r NEW_USER; gcloud iap web add-iam-policy-binding --project "$PROJECT_ID" --region="$REGION" --resource-type=cloud-run --service=linkcast-ui-dev --member="user:$NEW_USER" --role=roles/iap.httpsResourceAccessor
```

Nothing else is needed (#262): the first sign-in creates the user, with the welcome episode in their feed (#267), and shows the feed address and the sending token once, in "Connections", with the setup guides.

The sign-in screen of the project can stay in "Testing", either way: an app that asks only for name and address [needs no list of test users](https://support.google.com/cloud/answer/15549945).

## Removing a user

`user remove <address> --env <env>` with `--access-only` closes the access; `--all` also deletes what the user produced. `user reopen` undoes the first. Both options, what they delete and how long `--all` takes (the Mac must stay awake; the same command run again finishes a removal that stopped) are in [ctl.md](ctl.md#removing-and-reopening-a-user).

Admit accounts one by one. A group or a domain in the role of the page cannot be removed by the command, which then deletes nothing.

## The limit of a user

A user has the `DAILY_EPISODE_LIMIT` of the environment. To give one their own, or to bring the default back:

```bash
printf 'Address: '; read -r NEW_USER; ./linkcast-ctl.sh user limit "$NEW_USER" 10 --env dev
```

```bash
printf 'Address: '; read -r NEW_USER; ./linkcast-ctl.sh user limit "$NEW_USER" default --env dev
```

It applies at the next link. The most the environment can process in a day is the sum of the limits of its active users.

## A leaked token

- **An own token:** its user regenerates it in "Connections" of the page. The old one stops at once, with no deploy. To stop one without them, delete its field (`feed_token` or `sending_token`) from their entry in the Firestore console.

- **A service token:** delete its field (`service_feed_token` or `service_sending_token`). Set `SECRET` to the name of its secret: `$FEED_TOKEN_SECRET` for `service_feed_token`, `$API_SECRET_NAME` for `service_sending_token`. Add a new random value to it:

  ```bash
  python3 -c "import secrets; print(secrets.token_urlsafe(32), end='')" | gcloud secrets versions add "$SECRET" --data-file=- --project "$PROJECT_ID"
  ```

  Then write its hash in the field. This command prints the hash, which is not a secret:

  ```bash
  gcloud secrets versions access latest --secret="$SECRET" --project "$PROJECT_ID" | shasum -a 256
  ```

  No deploy is needed. Whatever already uses that service token (the podcast app for the feed one, the senders for the sending one) must get the new value.

## Rollout in `dev`

One time, after the merge. `dev` does not work for its users from step 1 to step 4. Links sent in that time are refused or deleted, so start after the day's digest. **M** is the maintainer in their own terminal, **W** a worker session.

| Step | Who | What | Check |
|---|---|---|---|
| 0. Merge the PR, update `main` | M | on GitHub | CI is green; nothing is deployed |
| 1. Role of `FEED_SA`, entry of the maintainer, service tokens | M | [block A](#block-a-the-maintainer) | the feed address and the sending token are shown: keep them for step 4 |
| 2. Workflow, entry, page backend, feed service | W | `./pipeline-deploy.sh dev workflow entry ui-api`, then `./gcp-deploy.sh dev` | a wrong token gets `401` from the entry and `404` from the feed service, never `503` |
| 3. Delete the data of `dev` | M | [block B](#block-b-delete-the-data-of-dev), at least 30 minutes after the last run | one `done` line for each part |
| 4. New values in the tools | M | [below](#new-values-in-the-tools) | before the change, the old podcast address and the old token of the extension are refused |
| 5. Real run | M, then W reads the logs | `./gcp-deploy.sh dev`, which checks with the service token, then [block C](#block-c-a-second-user) | two users, two feeds |
| 6. Close what is not needed | M | [block D](#block-d-close-old-access) | the page still opens the list, and the podcast app the feed |

This rollout was of #260; since #262 the page reads no secret.

**Why this order.** The new secret values come before the deploys, so that the page backend of that time starts with the right one. The data is deleted after the new entry, so that no link without a user arrives meanwhile. The deploys run with the services open: their checks call them from outside.

**If something fails**, fix it and deploy again. To return to the old code, revert the PR and deploy: until step 6 it starts, and accepts the service tokens as its single tokens. The deleted data does not come back.

### Block A: the maintainer

The address must be the Google account that opens the web page. The command takes the active `gcloud` account: if that is another one, write the right address in its place. After a mistake, or if the values are lost before step 4, delete the entry in the Firestore console, run the last command again and repeat step 2 for `ui-api`.

```bash
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/datastore.viewer --condition=None
```

```bash
./linkcast-ctl.sh user add "$(gcloud config get account)" --env dev --service-tokens
```

### Block B: delete the data of `dev`

**This cannot be undone.** `reset all` deletes the episodes, links, step files, history and counters of `dev`. It keeps the cover, `test-episode.mp3`, `settings/dev`, `users` and everything of `prod` ([ctl.md](ctl.md)). It runs only with the entry closed.

```bash
./linkcast-ctl.sh stop --env dev
```

```bash
gcloud workflows executions list linkcast-episode-dev --location="$REGION" --project "$PROJECT_ID" --filter="state=ACTIVE OR state=QUEUED"
```

The list must be empty: a run that ends after the deletion writes its link again, incomplete, and a later `reset` does not find it.

```bash
./linkcast-ctl.sh reset all --env dev
```

If BigQuery refuses the rows of the last 30 minutes, wait and run it again before `start`.

```bash
./linkcast-ctl.sh start --env dev
```

### New values in the tools

| Where | Value | How |
|---|---|---|
| Podcast app | the new feed address | remove the old podcast, subscribe to the new address |
| Chrome extension, options page | the sending token | type it in place of the old one |
| Digest connector, in the settings of Claude | the sending token | remove the connector and add it again; set `send_links` to "Always allow" again ([digest-connector.md](digest-connector.md)) |
| `~/.config/linkcast/api-secret-dev` | the sending service token | [ui.md](ui.md#block-b-the-service-token), once |

The web page, its bookmark, the iPhone shortcut and `scripts/feed-url.sh` need no change.

### Block C: a second user

Add the second user with [`user add`](#a-new-user). Subscribe to the printed feed address: the feed holds only the welcome episode. Copy the printed sending token and save it from the clipboard:

```bash
( umask 077; pbpaste > "$HOME/.config/linkcast/second-user-token" )
```

Put the address of a real article in place of the example:

```bash
LINKCAST_SECRET_FILE="$HOME/.config/linkcast/second-user-token" scripts/send-link.sh "https://example.com/article"
```

```bash
rm "$HOME/.config/linkcast/second-user-token"
```

Then send one link from the extension and one from the digest connector. Each episode must be only in the feed of its user, and the page must not show the link of the second user. The worker then reads the application logs and the arguments of the runs since step 2, looks for an address of a person and for the forms of a token, and reports counts, not values.

### Block D: close old access

This disables every version of the two secrets except the newest, which holds the service token. A disabled version can be enabled again.

```bash
for secret in "$FEED_TOKEN_SECRET" "$API_SECRET_NAME"; do
  gcloud secrets versions list "$secret" --project "$PROJECT_ID" --filter="state:ENABLED" --sort-by=~createTime --format="value(name.basename())" | tail -n +2 |
    while read -r version; do
      gcloud secrets versions disable "$version" --secret="$secret" --project "$PROJECT_ID" </dev/null
    done
done
```

```bash
gcloud secrets remove-iam-policy-binding "$FEED_TOKEN_SECRET" --project "$PROJECT_ID" --member="serviceAccount:${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/secretmanager.secretAccessor
```

```bash
gcloud secrets remove-iam-policy-binding "$API_SECRET_NAME" --project "$PROJECT_ID" --member="serviceAccount:${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/secretmanager.secretAccessor
```

## `prod` and a new project

- `prod`: before its next deploy run block A, and after it block D, with `config/prod.env` loaded and `prod` in the commands.
- A new project: [setup.md](setup.md) and [pipeline.md](pipeline.md) create the two secrets empty and deploy the feed service, then [the welcome episode](ctl.md#the-welcome-episode) is published and `user add --service-tokens` writes the first versions.
