# Runbook: users and their tokens

Every link has a user, and each feed holds only the links of its user (#260). A user is a document of the Firestore collection `users`, with the hashes of their tokens. **The maintainer runs this runbook by hand.** `linkcast-ctl user` is refused to sessions.

Every command runs from the root of the checkout on `main`. `linkcast-ctl.sh` needs nothing loaded. The raw `gcloud` commands of this page run after:

```bash
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
```

## Tokens

| Token | Who has it | Where it opens |
|---|---|---|
| feed token | each user | their feed, in the address |
| sending token | each user | the entry: `/links`, `/retry`, `/mcp` |
| two service tokens | the maintainer only | the same user; the values of the secrets `FEED_TOKEN_SECRET` and `API_SECRET_NAME` |

A feed token never sends links, and a sending token never reads a feed. Firestore holds only hashes: a value that is lost cannot be read again.

## A new user

The address must be their Google account, where the environment has the web page. Type it when asked:

```bash
printf 'Address: '; read -r NEW_USER; ./linkcast-ctl.sh user add "$NEW_USER" --env dev
```

The command admits the address to the page in IAP, then creates the user and prints its address. It prints an invitation email in Italian, with the address of the page, the feed address and the sending token, and copies it to the clipboard (#269). Both addresses are on the [custom domains](ui.md#custom-domains-the-maintainer), where they are set. Paste it in your mail and send it to that address. The values are shown once, and LinkCast sends nothing. Nothing else is needed by hand for a new user: no `gcloud` command, no role, no deploy. The test user of [`linkcast-ctl verify`](ctl.md#verifying-an-environment) has the mark `test_user`: that command creates and removes it, so `user add` is not used for it.

With no page it gives no access and no email, and prints the two values: give them to the user by a private channel. It does the same with `--service-tokens`, where it gives the access. The access needs one API, [enabled in "Round 1" of ui.md](ui.md). `--dry-run` only checks. If it fails, run it again; a message says when the address can already open the page. The user works at once, with no deploy, and their feed holds the welcome episode (#267): [publish its template](ctl.md#the-welcome-episode) first, or the command creates nothing. Its title links to the page of the environment, when there is one. Users created before #267 get none.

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

## The texts of the sections

Each user can change what the parts of their episodes tell, in "Customize" of the page (#305). The texts apply to all their links, from the next episode written. Those of the title and of the opening apply to every article. Those of the body do not apply to a short article, with up to 760 words of prose. A user who changes nothing gets the defaults. You set up nothing. `user remove --all` deletes the texts.

## Removing a user

`user remove <address> --env <env>` with `--access-only` closes the access; `--all` also deletes what the user produced. `user reopen` undoes the first. Both options, what they delete and when `--all` stops (the same command run again finishes it) are in [ctl.md](ctl.md#removing-and-reopening-a-user).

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

## A new project

Terraform creates the two secrets empty ([terraform-dev.md](terraform-dev.md)), [setup.md](setup.md) and [pipeline.md](pipeline.md) deploy the services, then [the welcome episode](ctl.md#the-welcome-episode) is published and `user add --service-tokens` writes the first versions. For `prod`, follow [prod-deploy.md](prod-deploy.md).
