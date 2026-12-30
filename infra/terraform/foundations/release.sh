#!/usr/bin/env bash
# The step of the release trigger (release.tf, #356): clones the public
# repository and runs the deploy.sh of main, unattended. ENVIRONMENT, PROJECT_ID,
# REGION, BUCKET_NAME, PIPELINE_BUCKET, TAG and SETTINGS come from the trigger.
set -euo pipefail

git clone --quiet https://github.com/nuccio/linkcast /workspace/linkcast
cd /workspace/linkcast
git log -1 --format='Commit %H: %s'

# The values that deploy.sh reads; git ignores the file.
printf '%s="%s"\n' PROJECT_ID "$PROJECT_ID" REGION "$REGION" BUCKET_NAME "$BUCKET_NAME" \
  PIPELINE_BUCKET "$PIPELINE_BUCKET" >"config/$ENVIRONMENT/gcp.env"

args=(--env "$ENVIRONMENT" --unattended)
case $SETTINGS in
  applied) args+=(--settings-applied) ;;
  unchanged) ;;
  *)
    printf 'release: _SETTINGS must be applied or unchanged\n' >&2
    exit 1
    ;;
esac
[[ $TAG == "none" ]] || args+=(--tag "$TAG")
./deploy.sh "${args[@]}"
