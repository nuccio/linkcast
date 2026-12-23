#!/bin/bash
# Send one link, with or without a brief, to POST /links of the linkcast entry function.
#
# Usage: scripts/send-link.sh <url> [brief]
#   The brief is not spoken: it goes into the episode notes. Without one the notes show the
#   brief the rewrite step writes (#191).
#
# Environment:
#   LINKCAST_ENV          dev (default) or prod
#   LINKCAST_SECRET_FILE  a file with a sending token (the maintainer's: the sending service token);
#                         default ~/.config/linkcast/api-secret-<env>
#   LINKCAST_ENTRY_URL    the entry address; default: the content of
#                         ~/.config/linkcast/entry-url-<env>
#
# Runbook: infra/digest-sender.md. The secret never goes on a command line, to
# the output or to a trace, and the brief is never printed.

# Tracing is never on: switch it off even when the caller started bash with -x.
set +x
set -u

fail() {
  printf 'send-link: %s\n' "$1" >&2
  exit "${2:-2}"
}

for tool in curl jq; do
  command -v "$tool" >/dev/null 2>&1 || fail "$tool is required but not installed"
done

{ [ "$#" -eq 1 ] || [ "$#" -eq 2 ]; } || fail "usage: send-link.sh <url> [brief]"
url=$1
brief=${2-}

environment=${LINKCAST_ENV-dev}
case "$environment" in
  dev | prod) ;;
  *) fail "LINKCAST_ENV must be dev or prod" ;;
esac

config_dir="$HOME/.config/linkcast"
secret_file=${LINKCAST_SECRET_FILE:-$config_dir/api-secret-$environment}

[ -f "$secret_file" ] || fail "the secret file is missing: $secret_file"

mode=$(stat -c %a "$secret_file" 2>/dev/null || stat -f %Lp "$secret_file" 2>/dev/null) ||
  fail "cannot read the mode of the secret file"
[ "$mode" = "600" ] || fail "the secret file must have mode 600, it has $mode: $secret_file"

if git -C "$(dirname "$secret_file")" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  fail "the secret file is inside a git working tree: $secret_file"
fi

# The command substitution strips the trailing newlines.
secret=$(<"$secret_file")
[ -n "$secret" ] || fail "the secret file is empty: $secret_file"

entry_url=${LINKCAST_ENTRY_URL-}
if [ -z "$entry_url" ] && [ -f "$config_dir/entry-url-$environment" ]; then
  entry_url=$(<"$config_dir/entry-url-$environment")
fi
[ -n "$entry_url" ] || fail "no entry address: set LINKCAST_ENTRY_URL or write $config_dir/entry-url-$environment"
entry_url=${entry_url%/}

response=$(mktemp) || fail "cannot create a temporary file"
trap 'rm -f "$response"' EXIT

# The body comes from jq, so quotes and newlines in the brief are safe. The
# Authorization header is a file descriptor made by printf (a shell builtin),
# so the secret is in no process argument; curl reads the body from stdin.
status=$(
  jq -n --arg url "$url" --arg brief "$brief" '{url: $url, brief: $brief}' |
    curl --silent --show-error --max-time 30 --output "$response" \
      --write-out '%{http_code}' \
      --request POST \
      --header 'Content-Type: application/json' \
      --header @<(printf 'Authorization: Bearer %s\n' "$secret") \
      --data-binary @- \
      "$entry_url/links" 2>/dev/null
) || fail "could not reach the entry" 1

case "$status" in
  202)
    execution=$(jq -r '.execution // empty' "$response" 2>/dev/null)
    printf '202 execution=%s\n' "$execution"
    ;;
  400) fail "400: the entry rejected the url or the brief" 1 ;;
  401) fail "401: the entry rejected the token (revoked, deleted or wrong environment)" 1 ;;
  429) fail "429: the daily limit is reached, the link was not queued" 1 ;;
  503) fail "503: the entry could not start the execution, the link was not queued" 1 ;;
  *) fail "unexpected status $status from the entry" 1 ;;
esac
