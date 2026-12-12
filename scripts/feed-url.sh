#!/bin/bash
# Copy the feed URL of one environment to the clipboard (#172).
#
# Usage: scripts/feed-url.sh [dev|prod] [--print]
#   The URL is <feed service address>/feed/<feed token>/feed.xml. It contains
#   the feed token, so by default it is only copied, never printed; --print
#   also shows it.
#
# Environment:
#   LINKCAST_ENV  dev (default) or prod, used when no environment is given
#   PROJECT_ID    the GCP project, from setup.sh (source setup.sh)
#   REGION        the region of the feed service, from setup.sh
#
# The script only reads: the address of linkcast-feed-<env> from Cloud Run and
# the secret feed-token-<env> from Secret Manager. The maintainer runs it by
# hand on the Mac, logged in with gcloud; sessions never run it against the real
# project. Runbook: "The feed URL" in infra/setup.md.

# Tracing is never on: switch it off even when the caller started bash with -x.
set +x
set -u

fail() {
  printf 'feed-url: %s\n' "$1" >&2
  exit "${2:-2}"
}

environment=""
show=0
for arg in "$@"; do
  case "$arg" in
    --print)
      [ "$show" -eq 0 ] || fail "usage: feed-url.sh [dev|prod] [--print]"
      show=1
      ;;
    dev | prod)
      [ -z "$environment" ] || fail "usage: feed-url.sh [dev|prod] [--print]"
      environment=$arg
      ;;
    *) fail "usage: feed-url.sh [dev|prod] [--print]" ;;
  esac
done

if [ -z "$environment" ]; then
  environment=${LINKCAST_ENV-dev}
  case "$environment" in
    dev | prod) ;;
    *) fail "LINKCAST_ENV must be dev or prod" ;;
  esac
fi

for tool in gcloud pbcopy; do
  command -v "$tool" >/dev/null 2>&1 || fail "$tool is required but not installed"
done

[ -n "${PROJECT_ID-}" ] || fail "PROJECT_ID is not set: run source setup.sh from the repository root"
[ -n "${REGION-}" ] || fail "REGION is not set: run source setup.sh from the repository root"

service_url=$(gcloud run services describe "linkcast-feed-$environment" \
  --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)' 2>/dev/null) ||
  fail "could not read the service address of linkcast-feed-$environment: check that gcloud is logged in and PROJECT_ID and REGION are right" 1
[ -n "$service_url" ] || fail "the service address is empty" 1
service_url=${service_url%/}

token=$(gcloud secrets versions access latest --secret="feed-token-$environment" \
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
