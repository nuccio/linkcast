# Runbook: the digest sender (#131)

**Since #151 the digest no longer uses this sender once the digest reader runs** ([digest-reader.md](digest-reader.md)): the reader reads the Notion page in the cloud and starts the workflow directly, with no Mac and no API secret. `scripts/send-link.sh` and `scripts/send-digest.sh` stay as manual tools, for example to resend an older day.

The daily digest is produced by the scheduled Claude task "Digest agenti AI (feriali)", which runs in the Claude desktop app on the maintainer's Mac and writes a Notion page: a list of links, each with a brief. `scripts/send-link.sh` sends each link to `POST /links` of `linkcast-entry-<env>`, with the API secret. **The maintainer runs this runbook by hand** on the Mac, from their own terminal. Sessions never run it, and never read the secret file: `.claude/settings.json` denies `Read(~/.config/linkcast/**)` to every session.

The commands are for `dev`, where all the steps are still mocks and the daily limit is 50. For `prod` (limit 20), first run the loading line with `config/prod.env` (`set -a; source gcp.env; source config/prod.env; set +a`), then run the same commands with `prod` in place of `dev` in the names and `LINKCAST_ENV=prod` for the script. Nothing real is written in this repository: the secret and the address of the entry live only in `~/.config/linkcast/`.

The script takes `url` and, optionally, `brief` (the brief is not spoken: it goes into the episode notes; without one, the entry starts the episode with an empty brief and the notes show the brief the rewrite step writes, #191), reads the secret from `~/.config/linkcast/api-secret-<env>` (or `LINKCAST_SECRET_FILE`) and the address from `~/.config/linkcast/entry-url-<env>` (or `LINKCAST_ENTRY_URL`), and refuses to run when the secret file is missing, empty, inside a git working tree or has a mode other than `600`. It prints the status and the execution id on `202`; `400`, `401`, `429` and `503`, and any other status, give a one-line message and a non-zero exit code. It never retries: a `429` or a `503` is reported in the digest, never queued.

## Digest 1: Preconditions

- [ ] #3 is merged and the entry of the chosen environment is redeployed with the secret (see [pipeline.md](pipeline.md)).
- [ ] The secret exists in Secret Manager under the name `API_SECRET_NAME` of `config/dev.env`.
- [ ] `gcloud` on the Mac is logged in as the owner.
- [ ] The variables are loaded, so that `PROJECT_ID`, `REGION` and `API_SECRET_NAME` are set: from the repository root, run `set -a; source gcp.env; source config/dev.env; set +a`.
- [ ] `curl` and `jq` are installed: `curl --version` and `jq --version`.
- [ ] `.claude/settings.json` still denies `Read(~/.config/linkcast/**)`.

## Digest 2: Secret file

The value is written without printing it:

```bash
umask 077 && mkdir -p ~/.config/linkcast
gcloud secrets versions access latest --secret="$API_SECRET_NAME" --project="$PROJECT_ID" > ~/.config/linkcast/api-secret-dev
chmod 600 ~/.config/linkcast/api-secret-dev
```

## Digest 3: Entry address file

```bash
gcloud run services describe linkcast-entry-dev --region="$REGION" --format='value(status.url)' > ~/.config/linkcast/entry-url-dev
```

## Digest 4: Check

```bash
ls -l ~/.config/linkcast/
git -C ~/.config/linkcast rev-parse
```

Expected: `-rw-------` for both files, and the `git` command fails with `not a git repository`.

## Digest 5: Test call

From the repository root, with a test URL and brief (it counts against the daily limit):

```bash
scripts/send-link.sh "https://example.com/digest-test" "Test of the digest sender."
```

The brief is optional: `scripts/send-link.sh "https://example.com/digest-test"` sends the link alone.

Expected: `202 execution=<id>`. A `401` means the secret file and the entry do not hold the same version (repeat the Secret file step, then redeploy the entry); a `429` means the daily limit is reached.

## Digest 6: Scheduled task

The task "Digest agenti AI (feriali)" is a scheduled task of the Claude desktop app on the Mac, with the local checkout of this repository as its folder. It runs on the Mac, not as a cloud routine, because a cloud routine has no local file to read the secret from. The Mac must be on and the app open at the scheduled time.

Add this to the instructions of the task:

```text
For each article of the digest, after writing its brief, also run:

  scripts/send-link.sh "<url>" "<brief>"

Write the outcome next to the article in the Notion page: the execution id printed on success, or the one-line error. Do not retry a failed call and do not queue the link.

Run scripts/send-link.sh exactly as it is. Never edit, create, delete or commit any file in the repository, and never push. Never read anything under ~/.config/linkcast/.
```

The task needs permission to run `scripts/send-link.sh` and nothing else in the repository. When the app asks for it on the first run, allow that one command only (the rule is `Bash(scripts/send-link.sh *)`).

## Digest 7: Accepted risk

The digest task reads untrusted web pages and has write access to the local checkout, so a prompt injection could make it alter the script. The impact is bounded: the script can only add links to the entry within the daily limit of #14. If the secret leaks, it is revoked as described in #3, then Rotation below is repeated.

## Digest 8: Rotation

After a new version of the secret (#3), repeat the Secret file step. The old value then gets `401`. If the Chrome extension is installed, give it the new token too: [chrome-extension.md](chrome-extension.md#extension-5-rotation).

## Digest 9: Removal

```bash
rm ~/.config/linkcast/api-secret-dev ~/.config/linkcast/entry-url-dev
```
