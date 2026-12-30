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
#        ./linkcast-ctl.sh welcome publish <file> --env dev|prod [--dry-run]
#        ./linkcast-ctl.sh verify --env dev|prod
#        ./linkcast-ctl.sh truncated --env dev|prod
#
# Worker sessions (AGENT_ROLE set) may use --env dev only; the tool refuses prod,
# and refuses `user` for dev too, and `welcome`.
# The value of --env alone decides which file is read: config/<env>/gcp.env, as
# data (scripts/read-env.sh: no source, no printing), so a session never opens that
# file itself. Values of the shell are never used.
#
# Needs PROJECT_ID and REGION from that file; reset also needs
# PIPELINE_BUCKET and BUCKET_NAME; start, stop and status call gcloud; settings
# show|set, watch, truncated and user limit need only PROJECT_ID; user add needs PROJECT_ID,
# REGION and BUCKET_NAME; welcome publish needs PROJECT_ID and BUCKET_NAME. The login is the gcloud login of
# the owner (a worker session: its impersonated Application Default Credentials).
# user add also admits the address to the web page in IAP, where there is one, and there
# prints an invitation email and copies it with pbcopy (not with --service-tokens). The
# addresses it shows are on UI_DOMAIN and FEED_DOMAIN of that file, when they are set.
# user remove needs PROJECT_ID, REGION and BUCKET_NAME, user reopen PROJECT_ID and
# REGION; remove --all stops while a link is in progress: run it again later.
# verify proves that the environment works, with the test user TEST_USER, and removes it;
# it needs PROJECT_ID, REGION, PIPELINE_BUCKET, BUCKET_NAME and TEST_USER.
# Runbook: infra/ctl.md.
set -euo pipefail

cd "$(dirname "$0")"

# Without a valid --env, and for help, nothing is read: the tool prints its usage.
environment="" previous="" help=0
for arg in "$@"; do
  case $arg in
    --env=*) environment=${arg#--env=} ;;
    -h | --help) help=1 ;;
    *) if [[ $previous == --env ]]; then environment=$arg; fi ;;
  esac
  previous=$arg
done
unset PROJECT_ID REGION PIPELINE_BUCKET BUCKET_NAME TEST_USER UI_DOMAIN FEED_DOMAIN
if [[ ($environment == dev || $environment == prod) && $help -eq 0 ]]; then
  source scripts/read-env.sh
  read_gcp_env "$PWD" "$environment" || { printf 'linkcast-ctl: %s\n' "$ENV_ERROR" >&2; exit 2; }
  for name in PROJECT_ID REGION PIPELINE_BUCKET BUCKET_NAME TEST_USER UI_DOMAIN FEED_DOMAIN; do
    if [[ -n ${!name} ]]; then export "$name"; fi
  done
fi

# gcloud and pbcopy start while a Google client is open: the fork handlers of gRPC
# then print notices. The child never uses gRPC, so they are off.
export GRPC_ENABLE_FORK_SUPPORT=0
PYTHONPATH=src exec uv run --group ctl python -m linkcast.ctl "$@"
