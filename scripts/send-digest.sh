#!/bin/bash
# Send every link of a digest Markdown file to the linkcast entry function, by
# calling scripts/send-link.sh once per item, in order.
#
# Usage: scripts/send-digest.sh --env dev|prod [--dry-run] <digest.md>
#
# An item is a numbered line with a Markdown link, followed by its brief on
# one or more indented lines, as in scripts/digests/2026-12-07.md:
#
#   1. **[Paper]** [**Title**](https://example.com/article)
#      Brief of the article.
#
# The whole file is read first: a file with no item, or an item without a URL
# or a brief, stops the script before anything is sent. With --dry-run it lists
# the items and sends nothing. After a failed link it goes on with the next
# one, but it stops at once on 401 (wrong token), 429 (daily limit reached)
# and on a local error of send-link.sh (secret file, address, tools), because
# every next link would fail the same way. It never retries.
#
# --env is passed to send-link.sh, which reads the files of that environment.
# Runbook: infra/digest-sender.md.

set -u

usage() {
  printf 'usage: send-digest.sh --env dev|prod [--dry-run] <digest.md>\n' >&2
  exit 2
}

fail() {
  printf 'send-digest: %s\n' "$1" >&2
  exit 2
}

trim() {
  local s=$1
  s=${s%$'\r'}
  s=${s#"${s%%[![:space:]]*}"}
  s=${s%"${s##*[![:space:]]}"}
  printf '%s' "$s"
}

dry_run=0
digest=""
environment=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run) dry_run=1 ;;
    --env)
      [ -z "$environment" ] || usage
      case "${2-}" in
        dev | prod) environment=$2 ;;
        *) usage ;;
      esac
      shift
      ;;
    -*) usage ;;
    *)
      [ -z "$digest" ] || usage
      digest=$1
      ;;
  esac
  shift
done
[ -n "$environment" ] && [ -n "$digest" ] || usage
[ -f "$digest" ] && [ -r "$digest" ] || fail "cannot read the digest file: $digest"

item_re='^[0-9]+\.[[:space:]]'
url_re='\]\((https?://[^)[:space:]]+)\)'
brief_re='^[[:space:]]+[^[:space:]]'

urls=()
briefs=()
count=0
in_item=0

while IFS= read -r line || [ -n "$line" ]; do
  line=${line%$'\r'}
  if [[ $line =~ $item_re ]]; then
    count=$((count + 1))
    in_item=1
    [[ $line =~ $url_re ]] || fail "item $count has no http(s) link"
    urls[count]=${BASH_REMATCH[1]}
    briefs[count]=""
  elif [ "$in_item" -eq 1 ] && [[ $line =~ $brief_re ]]; then
    text=$(trim "$line")
    if [ -z "${briefs[count]}" ]; then
      briefs[count]=$text
    else
      briefs[count]="${briefs[count]} $text"
    fi
  else
    in_item=0
  fi
done <"$digest"

[ "$count" -gt 0 ] || fail "no link found in $digest"
for ((i = 1; i <= count; i++)); do
  [ -n "${briefs[i]}" ] || fail "item $i has no brief"
done

if [ "$dry_run" -eq 1 ]; then
  for ((i = 1; i <= count; i++)); do
    printf '%d/%d %s (brief: %d characters)\n' "$i" "$count" "${urls[i]}" "${#briefs[i]}"
  done
  printf '%d links, nothing sent (dry run)\n' "$count"
  exit 0
fi

send_link="$(cd "$(dirname "$0")" && pwd)/send-link.sh"
sent=0
failed=0

for ((i = 1; i <= count; i++)); do
  # send-link.sh never prints the brief or the secret.
  output=$(bash "$send_link" --env "$environment" "${urls[i]}" "${briefs[i]}" 2>&1)
  status=$?
  printf '%d/%d %s: %s\n' "$i" "$count" "${urls[i]}" "$output"
  if [ "$status" -eq 0 ]; then
    sent=$((sent + 1))
    continue
  fi
  failed=$((failed + 1))
  case "$output" in
    *"401:"* | *"429:"*) stop=1 ;;
    *) stop=$((status == 2)) ;;
  esac
  if [ "$stop" -eq 1 ]; then
    printf 'stopped: the next links would fail the same way\n'
    break
  fi
done

not_sent=$((count - sent - failed))
printf 'sent %d, failed %d, not sent %d\n' "$sent" "$failed" "$not_sent"
[ "$failed" -eq 0 ] && [ "$not_sent" -eq 0 ]
