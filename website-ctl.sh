#!/usr/bin/env bash
# Takes the website linkcast.it offline and back online, and shows its status.
# See "Take the site offline" in infra/website.md.
# Usage: ./website-ctl.sh start|stop|status
#   status  asks each domain; it needs no login.
#   stop    disables the site on Firebase Hosting, without deleting it.
#   start   publishes main again, with website-deploy.sh.
#
# The domains are one Hosting site, in prod, so they stop and start together.
# PROJECT_ID is read from config/prod/gcp.env, as data (scripts/read-env.sh).
set -euo pipefail

USAGE="usage: ./website-ctl.sh start|stop|status"
SITE="linkcast-it"
MAIN="linkcast.it"
DOMAINS="$MAIN www.linkcast.it linkcast.online linkcast.org"

say() { printf '%s\n' "$*"; }
die() { printf 'website ctl: %s\n' "$*" >&2; exit 1; }

state_of() {
  # state_of <domain>: what a visitor gets there.
  local answer code target
  answer=$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' --max-time 30 "https://$1/") \
    || { say "error: no answer"; return; }
  code=${answer%% *}
  target=${answer#* }
  if [[ $code == 404 ]]; then
    say "offline"
  elif [[ $1 == "$MAIN" && $code == 200 ]]; then
    say "online"
  elif [[ $1 != "$MAIN" && $code == 30? && $target == "https://$MAIN/" ]]; then
    say "redirects to $MAIN"
  else
    say "error: HTTP $code"
  fi
}

show_status() {
  local domain state failed=0
  for domain in $DOMAINS; do
    state=$(state_of "$domain")
    say "$domain: $state"
    [[ $state != error* ]] || failed=1
  done
  return "$failed"
}

stop_site() {
  local reply=""
  source scripts/read-env.sh
  read_gcp_env "$PWD" prod || die "$ENV_ERROR"
  require_vars config/prod/gcp.env PROJECT_ID || die "$ENV_ERROR"
  type -P firebase >/dev/null 2>&1 || die "missing tool: firebase (install it with: brew install firebase-cli)"
  printf 'This takes %s offline, with its other domains. Type stop to confirm: ' "$MAIN"
  read -r reply || true
  [[ $reply == "stop" ]] || die "not confirmed, nothing changed"
  firebase hosting:disable --site "$SITE" --project "$PROJECT_ID" --force \
    || die "could not stop the site (no login? run: firebase login)"
}

start_site() {
  ./website-deploy.sh || die "website-deploy.sh failed: its message says why"
}

main() {
  [[ $# -eq 1 ]] || die "$USAGE"
  cd "$(dirname "${BASH_SOURCE[0]}")"
  case $1 in
    status) ;;
    stop) stop_site ;;
    start) start_site ;;
    *) die "$USAGE" ;;
  esac
  show_status
}

main "$@"
