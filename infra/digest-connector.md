# Runbook: the digest connector (#200)

The digest task of the Claude app hands its links to LinkCast through a personal custom connector of the maintainer's Claude account. The connector calls `POST /mcp` of the entry function `linkcast-entry-<env>`, with the user's sending token as `Authorization: Bearer`, the header the entry already checks. The route has one tool, `send_links`, which takes a list of items (`url` and an optional `brief`), at most `DIGEST_MAX_ITEMS` (`config/<env>/app.env`), and answers one line per item: `started` with the execution id, `duplicate`, `rejected: <reason>`, `limit_reached` or `error`. Each item counts against the same daily limit as `POST /links`; a URL already accepted the same day (Europe/Rome) is skipped, recorded in the Firestore collection `digest_links` (a hash of the URL, never the URL). **The maintainer runs this runbook by hand**, from their own terminal and their Claude account. Sessions never run it, and never read or change the digest task.

The commands are for `dev`; `prod` has its own connector, with its own address and token ([prod-deploy.md](prod-deploy.md), step 13).

What stays unproven until the run below: that the scheduled task calls the tool without waiting for an approval, that the connector accepts a server that answers only JSON and never opens a session, and that the call of a whole digest finishes within the connector's timeout (if not, lower `DIGEST_MAX_ITEMS`). If the task waits for an approval, the fallback is the Notion webhook of #200, and the connector stays useful from any Claude conversation.

## Connector 1: Deploy the entry

- [ ] The entry knows `DIGEST_MAX_ITEMS` and the route: if the ingress is closed, open it with `./linkcast-ctl.sh start --env dev`, then deploy:

```bash
./deploy.sh --env dev entry
```

`DIGEST_MAX_ITEMS` is a setting of the entry, applied with Terraform ([terraform.md](terraform.md#changing-a-setting)). Expected: the check at the end of the deploy passes. A `POST /mcp` without the token answers `401`, as every route.

## Connector 2: Add the connector to the Claude account

- [ ] In Claude, open "Customize", "Connectors", click "Add", then "Add custom connector". Paste the address for the connector of "Connections" (it ends in `/mcp`; it is not written in the repository) and click "Continue". "Sign-in method": "API key", your own sending token from "Connections". "Send as": "Authorization: Bearer", then "Add". The sign-in settings cannot be edited afterwards: to change the token, remove the connector and add it again.
- [ ] Open the connector and set the permission of `send_links` to **Always allow**, so that a scheduled task does not wait for an approval.

If your Claude account belongs to a Team or Enterprise organisation, only an owner (on Enterprise, also a person with that permission) can add the connector, everyone who uses it there sends links with your token, and the organisation may force approvals: say so before the run.

## Connector 3: Try it by hand

- [ ] In a conversation, ask Claude to send one public article with the tool. Expected: `1 started <execution id>` and `started 1 of 1`, and the episode in the feed once the workflow ends.
- [ ] Ask for the same link again. Expected: `1 duplicate`, no new execution. To send it again the same day, `./linkcast-ctl.sh reset limits --env dev` clears the records too.

## Connector 4: Add the step to the digest task

- [ ] Add the last step to the prompt of the digest task: the text is in the description of the pull request of #200, and nowhere in the repository.
- [ ] Trial of a few days: the episodes of the day are in the feed.

## Revoking the token

Regenerate the sending token in "Connections" ([users.md](users.md), "A leaked token"), then remove the connector and add it again with the new one. The Chrome extension needs it too. No deploy is needed.
