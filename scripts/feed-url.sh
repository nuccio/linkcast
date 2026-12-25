#!/bin/bash
# Copy the feed URL of one environment to the clipboard (#172).
#
# Usage: scripts/feed-url.sh --env dev|prod [--print]
#   The URL is <feed service address>/feed/<feed token>/feed.xml, with the
#   maintainer's feed service token (#260), so their episodes only. It contains
#   the token, so by default it is only copied, never printed; --print
#   also shows it.
#
# The value of --env alone decides which files are read: PROJECT_ID, REGION and
# the optional FEED_DOMAIN from config/<env>/gcp.env, FEED_TOKEN_SECRET from config/<env>/app.env, both
# as data (scripts/read-env.sh). Values of the shell are never used.
#
# The script only reads: the address of linkcast-feed-<env> from Cloud Run (not
# with FEED_DOMAIN) and the feed token secret of the environment from Secret Manager. The maintainer runs it by
# hand on the Mac, logged in with gcloud; sessions never run it against the real
# project. Runbook: "The feed URL" in infra/setup.md.

# Tracing is never on: switch it off even when the caller started bash with -x.
set +x
set -u

fail() {
  printf 'feed-url: %s\n' "$1" >&2
  exit "${2:-2}"
}

usage="usage: feed-url.sh --env dev|prod [--print]"
environment=""
show=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --print)
      [ "$show" -eq 0 ] || fail "$usage"
      show=1
      ;;
    --env)
      [ -z "$environment" ] || fail "$usage"
      case "${2-}" in
        dev | prod) environment=$2 ;;
        *) fail "$usage" ;;
      esac
      shift
      ;;
    *) fail "$usage" ;;
  esac
  shift
done
[ -n "$environment" ] || fail "$usage"

for tool in gcloud pbcopy; do
  command -v "$tool" >/dev/null 2>&1 || fail "$tool is required but not installed"
done

# The project and the secret name come from the files of the environment, as data.
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$root/scripts/read-env.sh"
read_app_env "$root" "$environment" || fail "$ENV_ERROR"
require_vars "config/$environment/app.env" FEED_TOKEN_SECRET || fail "$ENV_ERROR"
read_gcp_env "$root" "$environment" || fail "$ENV_ERROR"
require_vars "config/$environment/gcp.env" PROJECT_ID REGION || fail "$ENV_ERROR"
feed_token_secret=$FEED_TOKEN_SECRET

# The custom domain (#298), or the address of Cloud Run.
if [ -n "$FEED_DOMAIN" ]; then
  service_url="https://$FEED_DOMAIN"
else
  service_url=$(gcloud run services describe "linkcast-feed-$environment" \
    --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)' 2>/dev/null) ||
    fail "could not read the service address of linkcast-feed-$environment: check that gcloud is logged in and PROJECT_ID and REGION are right" 1
  [ -n "$service_url" ] || fail "the service address is empty" 1
  service_url=${service_url%/}
fi

token=$(gcloud secrets versions access latest --secret="$feed_token_secret" \
  --project "$PROJECT_ID" 2>/dev/null) ||
  fail "could not read the feed token of $environment: check that gcloud is logged in and PROJECT_ID is right" 1
[ -n "$token" ] || fail "the feed token is empty" 1

feed_url="$service_url/feed/$token/feed.xml"

# printf is a shell builtin, so the URL is in no process argument.
printf '%s' "$feed_url" | pbcopy || fail "could not copy to the clipboard" 1

printf 'The feed URL of %s is in the clipboard.\n' "$environment"
if [ "$show" -eq 1 ]; then
  printf '%s\n' "$feed_url"
fi
