# Runbook: the Chrome extension (#243)

One click on the LinkCast icon sends the address of the current tab to `POST /links` of `linkcast-entry-<env>`, with your sending token, as [send-link.sh](digest-sender.md) does with no brief. The code is in [chrome-extension/](../chrome-extension/manifest.json). **The maintainer runs this runbook by hand** on the Mac. Sessions never run it.

The commands are for `dev`. For `prod`, first run the loading line with `config/prod.env` (`set -a; source gcp.env; source config/prod.env; set +a`), then run the same commands with `prod` in place of `dev` in the names.

## Extension 1: Install

- [ ] The entry of the environment is deployed ([pipeline.md](pipeline.md)) and you have a user in it ([users.md](users.md)).
- [ ] The repository is cloned on the Mac, on `main`. Chrome runs the extension from this folder: do not use a temporary worktree.
- [ ] Open `chrome://extensions`, turn on "Developer mode", choose "Load unpacked" and select the folder `chrome-extension/`.
- [ ] Pin LinkCast to the toolbar.

## Extension 2: Settings

The settings page has the address of the entry and the API token, which is your sending token. It holds one environment at a time: the one of the saved address.

From the repository root, load the variables:

```bash
set -a; source gcp.env; source config/dev.env; set +a
```

- [ ] Right-click the icon, choose "Options".
- [ ] Copy the address of the entry and paste it into the first field:

```bash
gcloud run services describe linkcast-entry-dev --region="$REGION" --format='value(status.url)' | pbcopy
```

- [ ] Paste the sending token that `user add` printed once into the second field.
- [ ] Click "Save" and allow access to the address.
- [ ] Empty the clipboard:

```bash
pbcopy </dev/null
```

A saved token is never shown again: type a new one to replace it, or choose "Remove token". A new address needs its token typed again. Both values stay in the local storage of the extension, on this computer.

## Extension 3: Use

Click the icon on the page to send. The panel says whether the link was accepted; it does not follow the episode. Closing the panel does not stop the sending.

An address already accepted is not sent again: the panel offers "Send again". The extension forgets these addresses when Chrome closes or the extension is reloaded. After "No valid answer" the address is not counted as accepted, so opening the panel sends it again: look at the feed first.

## Extension 4: Update

```bash
git pull
```

Then, on `chrome://extensions`, click the reload button of LinkCast. The settings stay.

## Extension 5: Rotation

After your sending token is deleted ([users.md](users.md), "A leaked token"), it gets "The token was not accepted". The maintainer then uses the value of the secret `API_SECRET_NAME` in its place: repeat [Settings](#extension-2-settings), where the address stays, type that value and click "Save".

## Extension 6: Removal

On `chrome://extensions`, click "Remove" on LinkCast. Chrome deletes the saved address and token with it.

## Extension 7: First check

With `dev` in the settings:

- [ ] Send an article: the panel says "Sent to LinkCast".
- [ ] Find its episode in the `dev` feed.
- [ ] Open the panel again on the same page: it says "Already sent since Chrome started" and nothing is sent.
