# Runbook: resetting one environment (linkcast-ctl)

`linkcast-ctl reset` brings one environment (`dev` or `prod`) back to a clean state, by parts, without touching the other environment, the test episode or the cover. **The maintainer runs it by hand**, from the checkout on the Mac. Sessions never run it against the real project.

**Where it runs.** In the owner's own terminal (one where `AGENT_ROLE` is empty), in the checkout, with `uv`, the Google Cloud SDK (`gcloud`), and the variables of `setup.sh` loaded: `PROJECT_ID`, `REGION`, `PIPELINE_BUCKET` and `BUCKET_NAME`. It uses your Application Default Credentials.

## What each part deletes

| Part | Deletes |
|---|---|
| `limits` | Firestore documents `daily_limits/<env>-*` (the daily counters) |
| `work` | every object under `gs://$PIPELINE_BUCKET/<env>/` |
| `episodes` | every `.mp3` under `gs://$BUCKET_NAME/<env>/` except `test-episode.mp3`, then the Firestore `links` documents with `environment == <env>`; always together, files first |
| `history` | the BigQuery rows of `linkcast.step_runs` with `environment = <env>` |
| `all` | `episodes`, `work`, `history`, `limits`, in this order |

It never deletes the cover, `test-episode.mp3`, any object outside `<env>/`, or anything of the other environment. Every part is idempotent: after a failure, run the same command again to finish the job.

## Before you start: the entry must be closed

The tool reads the ingress of the entry function `linkcast-entry-<env>` with `gcloud run services describe`, and refuses to delete anything unless it is `internal`: while the entry accepts external traffic, a new link could be written during the reset. An ingress that cannot be read counts as open. Close the entry first with `linkcast-ctl stop --env <env>`, from the issue of the start, stop and status commands. Until that command exists, the entry is deployed with ingress `all` and the real run refuses on both environments; the dry run still works and says so.

## Steps

1. Load the variables and log in for the client libraries:

   ```bash
   cd linkcast && source setup.sh
   gcloud auth application-default login
   ```

   The first run of the tool installs the `ctl` dependency group (`google-cloud-firestore`, `google-cloud-bigquery`) in the local environment with `uv`.

2. See what would be deleted, with nothing deleted and no question asked:

   ```bash
   ./linkcast-ctl.sh reset all --env dev --dry-run
   ```

   Expected: per part, the counts and the names of the objects and documents (the first 20, then `... and N more`), never the text of an article; then `Dry run: nothing deleted.`

3. Run it for real:

   ```bash
   ./linkcast-ctl.sh reset all --env dev
   ```

   It prints the same list and asks you to type the environment name. Type `dev` to delete; anything else prints `Aborted: nothing deleted.` Expected: one `<part>: done` line per part.

   One part only: replace `all` with `limits`, `work`, `episodes` or `history`. For `prod`, use `--env prod` and type `prod`.

## The streaming buffer

The workflow writes the history rows with the BigQuery streaming insert. Rows written in the last ~30 minutes are still in the streaming buffer, and BigQuery refuses to delete them. The tool then says so in plain words and stops with an error. Wait and run the same command again: the parts already done find nothing left and pass.

## Checks

After a full reset of `dev`, a second dry run shows `0` for every part, and the feed bucket still has `gs://$BUCKET_NAME/dev/test-episode.mp3` and the cover:

```bash
gcloud storage ls "gs://$BUCKET_NAME/dev/"
```
