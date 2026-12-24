# Runbook: the Chrome extension (#243)

One click on the LinkCast icon sends the address of the current tab to `POST /links` of `linkcast-entry-<env>`, with your sending token, as [send-link.sh](digest-sender.md) does with no brief. The code is in [chrome-extension/](../chrome-extension/manifest.json). **The maintainer runs this runbook by hand** on the Mac. Sessions never run it.

The commands are for `dev`. For `prod`, first run the loading line with `config/prod/app.env` (`set -a; source config/prod/gcp.env; source config/prod/app.env; set +a`), then run the same commands with `prod` in place of `dev` in the names.

## Extension 1: Install

- [ ] The entry of the environment is deployed ([pipeline.md](pipeline.md)) and you have a user in it ([users.md](users.md)).
- [ ] Get the folder, one of two ways: download it from "Connections" of the page and unzip it into a folder that you keep (#262), or clone the repository on the Mac, on `main`. Chrome runs the extension from this folder: do not use a temporary worktree.
- [ ] Open `chrome://extensions`, turn on "Developer mode", choose "Load unpacked" and select the folder `chrome-extension/`.
- [ ] Pin LinkCast to the toolbar.

## Extension 2: Settings

The settings page has the address for the extension and the sending token, both given by "Connections". It holds one environment at a time: the one of the saved address.

From the repository root, load the variables:

```bash
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
```

- [ ] Right-click the icon, choose "Options".
- [ ] Copy the address for the extension from "Connections" and paste it into the first field. For `dev` it can also be read with `gcloud`:

```bash
gcloud run services describe linkcast-entry-dev --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)' | pbcopy
```

- [ ] Paste your sending token into the second field. "Connections" shows it once; "Regenerate" gives a new one.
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

Download the extension again from "Connections" and unzip it over the same folder, or:

```bash
git pull
```

Then, on `chrome://extensions`, click the reload button of LinkCast. The settings stay.

## Extension 5: Rotation

After your sending token is regenerated in "Connections", the extension gets "The sending token was not accepted". Repeat [Settings](#extension-2-settings): the address stays, type the new token and click "Save". Give the new token to the digest connector too.

## Extension 6: Removal

On `chrome://extensions`, click "Remove" on LinkCast. Chrome deletes the saved address and token with it.

## Extension 7: First check

With `dev` in the settings:

- [ ] Send an article: the panel says "Sent to LinkCast".
- [ ] Find its episode in the `dev` feed.
- [ ] Open the panel again on the same page: it says "Already sent since Chrome started" and nothing is sent.
