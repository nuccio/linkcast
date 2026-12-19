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
#   PROJECT_ID    the GCP project, from gcp.env (see "Loading the variables" in infra/setup.md)
#   REGION        the region of the feed service, from gcp.env
#
# The name of the feed token secret is read as data from FEED_TOKEN_SECRET in
# config/<env>.env of this checkout, never from the environment of the shell,
# so that dev loaded in the shell cannot leak into a prod run.
#
# The script only reads: the address of linkcast-feed-<env> from Cloud Run and
# the feed token secret of the environment from Secret Manager. The maintainer runs it by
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

[ -n "${PROJECT_ID-}" ] || fail "PROJECT_ID is not set: load gcp.env (Loading the variables in infra/setup.md)"
[ -n "${REGION-}" ] || fail "REGION is not set: load gcp.env (Loading the variables in infra/setup.md)"

parse_assignment() {
  # Splits a NAME=value line into P_NAME and P_VALUE. The value is bare (letters,
  # digits and . _ , / : @ + % = -) or inside one pair of double or single quotes,
  # with no ", $, backtick or backslash inside (a ' is fine in double quotes); anything else fails (an
  # export line, a space outside quotes, an unbalanced quote).
  local line=$1 name raw first last
  P_NAME=""
  P_VALUE=""
  [[ $line =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]] || return 1
  name=${BASH_REMATCH[1]}
  raw=${BASH_REMATCH[2]}
  case $raw in
    \"* | \'*)
      (( ${#raw} >= 2 )) || return 1
      first=${raw:0:1}
      last=${raw: -1}
      [[ $first == "$last" ]] || return 1
      raw=${raw:1:${#raw}-2}
      if [[ $first == '"' ]]; then
        [[ $raw == *[\"\$\`\\]* ]] && return 1
      else
        [[ $raw == *[\"\'\$\`\\]* ]] && return 1
      fi
      ;;
    *)
      [[ $raw == *[!A-Za-z0-9._,/:@+%=-]* ]] && return 1
      ;;
  esac
  P_NAME=$name
  P_VALUE=$raw
  return 0
}

# The secret name comes from the config file of the environment, as data.
config_file=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/config/$environment.env
[ -f "$config_file" ] || fail "config/$environment.env not found"
feed_token_secret=""
while IFS= read -r line || [ -n "$line" ]; do
  if parse_assignment "$line" && [ "$P_NAME" = "FEED_TOKEN_SECRET" ]; then
    feed_token_secret=$P_VALUE
  fi
done <"$config_file"
[[ $feed_token_secret =~ ^[a-z][a-z0-9-]{4,98}[a-z0-9]$ ]] ||
  fail "FEED_TOKEN_SECRET is missing or has an invalid form in config/$environment.env"

service_url=$(gcloud run services describe "linkcast-feed-$environment" \
  --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)' 2>/dev/null) ||
  fail "could not read the service address of linkcast-feed-$environment: check that gcloud is logged in and PROJECT_ID and REGION are right" 1
[ -n "$service_url" ] || fail "the service address is empty" 1
service_url=${service_url%/}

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
