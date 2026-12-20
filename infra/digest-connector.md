# Runbook: the digest connector (#200)

The digest task of the Claude app hands its links to LinkCast through a personal custom connector of the maintainer's Claude account. The connector calls `POST /mcp` of the entry function `linkcast-entry-<env>`, with the API secret as `Authorization: Bearer`, the header the entry already checks. The route has one tool, `send_links`, which takes a list of items (`url` and an optional `brief`), at most `DIGEST_MAX_ITEMS` (`config/<env>.env`), and answers one line per item: `started` with the execution id, `duplicate`, `rejected: <reason>`, `limit_reached` or `error`. Each item counts against the same daily limit as `POST /links`; a URL already accepted the same day (Europe/Rome) is skipped, recorded in the Firestore collection `digest_links` (a hash of the URL, never the URL). **The maintainer runs this runbook by hand**, from their own terminal and their Claude account. Sessions never run it, and never read or change the digest task.

The commands are for `dev`; `prod` gets its own connector, with its own address and token, in a later issue. Load the variables as [setup.md](setup.md#loading-the-variables) says.

What stays unproven until the run below: that the scheduled task calls the tool without waiting for an approval, that the connector accepts a server that answers only JSON and never opens a session, and that the call of a whole digest finishes within the connector's timeout (if not, lower `DIGEST_MAX_ITEMS`). If the task waits for an approval, the fallback is the Notion webhook of #200, and the connector stays useful from any Claude conversation.

## Connector 1: Deploy the entry

- [ ] The entry knows `DIGEST_MAX_ITEMS` and the route: if the ingress is closed, open it with `./linkcast-ctl.sh start --env dev`, then deploy:

```bash
./pipeline-deploy.sh dev entry
```

Expected: the check at the end of the deploy passes. A `POST /mcp` without the token answers `401`, as every route.

## Connector 2: Add the connector to the Claude account

- [ ] Claude, Settings, Connectors, Add custom connector. URL: the address of the entry followed by `/mcp` (`./linkcast-ctl.sh status --env dev` shows it; it is not written in the repository). Sign-in "API key", "Send as: Authorization: Bearer", the value of the secret `API_SECRET_NAME` of `dev`. The sign-in settings cannot be edited afterwards: to change the token, remove the connector and add it again.
- [ ] Open the connector and set the permission of `send_links` to **Always allow**, so that a scheduled task does not wait for an approval.

If your Claude account belongs to a Team or Enterprise organisation, an Owner adds the connector, and the organisation may force approvals: say so before the run.

## Connector 3: Try it by hand

- [ ] In a conversation, ask Claude to send one public article with the tool. Expected: `1 started <execution id>` and `started 1 of 1`, and the episode in the feed once the workflow ends.
- [ ] Ask for the same link again. Expected: `1 duplicate`, no new execution. To send it again the same day, `./linkcast-ctl.sh reset limits --env dev` clears the records too.

## Connector 4: Switch the digest over

The reader and the connector must never send the same day, or every episode is made twice.

- [ ] Pause the job of the reader:

```bash
gcloud scheduler jobs pause linkcast-digest-reader-dev --location="$REGION" --project="$PROJECT_ID"
```

- [ ] Add the last step to the prompt of the digest task: the text is in the description of the pull request of #200, and nowhere in the repository.
- [ ] Trial of a few days: the episodes of the day are in the feed, and `./linkcast-ctl.sh digest show --env dev` finds no import for those days.

## Connector 5: Go back to the reader

At any time, with nothing to migrate: remove the last step from the prompt, then

```bash
gcloud scheduler jobs resume linkcast-digest-reader-dev --location="$REGION" --project="$PROJECT_ID"
```

A separate issue, after the trial, removes the reader.

## Revoking the token

A new version of the secret, the deploy of the entry (`./pipeline-deploy.sh dev entry`, as in "Revocation" of [pipeline.md](pipeline.md)), and the connector removed and added again with the new value.
