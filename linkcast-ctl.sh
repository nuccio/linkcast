#!/bin/bash
# The maintainer's control tool for one LinkCast environment.
#
# Usage: ./linkcast-ctl.sh reset limits|work|episodes|history|all --env dev|prod [--dry-run]
#        ./linkcast-ctl.sh start|stop|status --env dev|prod
#        ./linkcast-ctl.sh settings show --env dev|prod
#        ./linkcast-ctl.sh settings set rewrite_model <model id> --env dev|prod [--dry-run]
#        ./linkcast-ctl.sh user add <address> --env dev|prod [--service-tokens] [--dry-run]
#        ./linkcast-ctl.sh user limit <address> <number|default> --env dev|prod
#        ./linkcast-ctl.sh user remove <address> --env dev|prod --access-only|--all [--dry-run]
#        ./linkcast-ctl.sh user reopen <address> --env dev|prod
#        ./linkcast-ctl.sh welcome publish <file> [--dry-run]
#        ./linkcast-ctl.sh verify --env dev
#
# Worker sessions (AGENT_ROLE set) may use --env dev only; the tool refuses prod,
# and refuses `user` for dev too, and `welcome`.
# When PROJECT_ID is not set, the names it needs are read from gcp.env as data (no
# source, no printing), so a session never opens that file itself.
#
# Needs PROJECT_ID and REGION (load `gcp.env`, see infra/setup.md); reset also needs
# PIPELINE_BUCKET and BUCKET_NAME; start, stop and status call gcloud; settings
# show|set, watch and user limit need only PROJECT_ID; user add needs PROJECT_ID,
# REGION and BUCKET_NAME; welcome publish needs PROJECT_ID and BUCKET_NAME. The login is the gcloud login of
# the owner (a worker session: its impersonated Application Default Credentials).
# user add also admits the address to the web page in IAP, where there is one, and there
# prints an invitation email and copies it with pbcopy (not with --service-tokens).
# user remove needs PROJECT_ID, REGION and BUCKET_NAME, user reopen PROJECT_ID and
# REGION; remove --all stops while a link is in progress: run it again later.
# verify proves that dev works, with the test user TEST_USER, and removes it; it needs
# PROJECT_ID, REGION, PIPELINE_BUCKET, BUCKET_NAME and TEST_USER.
# Runbook: infra/ctl.md.
set -euo pipefail

cd "$(dirname "$0")"

# In a worktree the file is in the root of the main checkout: read it there.
env_file=gcp.env
if [[ ! -f $env_file ]]; then
  common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || common=""
  if [[ -n $common && -f "$(dirname "$common")/gcp.env" ]]; then
    env_file="$(dirname "$common")/gcp.env"
  fi
fi
if [[ -z ${PROJECT_ID:-} && -f $env_file ]]; then
  while IFS= read -r line || [[ -n $line ]]; do
    if [[ $line =~ ^(PROJECT_ID|REGION|PIPELINE_BUCKET|BUCKET_NAME)=\"?([A-Za-z0-9._-]+)\"?$ ]]; then
      export "${BASH_REMATCH[1]}=${BASH_REMATCH[2]}"
    elif [[ $line =~ ^TEST_USER=\"?([A-Za-z0-9._%+@-]+)\"?$ ]]; then
      export "TEST_USER=${BASH_REMATCH[1]}"
    fi
  done <"$env_file"
fi

PYTHONPATH=src exec uv run --group ctl python -m linkcast.ctl "$@"
