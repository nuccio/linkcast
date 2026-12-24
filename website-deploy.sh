#!/usr/bin/env bash
# Publishes the website linkcast.it (#295): checks the checkout, deploys to
# Firebase Hosting in the project of prod and checks that the site answers. Run
# by the maintainer, from their own terminal; see "Deploy" in infra/website.md.
# Usage: ./website-deploy.sh [--dry-run]
#
# The site is one, in prod: PROJECT_ID is read from config/prod/gcp.env, as data
# (scripts/read-env.sh). The script never logs in or out, and never prints the
# output of firebase, which can hold the project id.
set -euo pipefail
umask 077

# Repository hooks and fsmonitor must not run during a deploy.
git() { command git -c core.hooksPath=/dev/null -c core.fsmonitor=false "$@"; }

ADDRESS="https://linkcast.it/"
USAGE="usage: ./website-deploy.sh [--dry-run]"
DRY_RUN=0
COMMIT=""
LOG=""

say() { printf '%s\n' "$*"; }
die() { printf 'website deploy: %s\n' "$*" >&2; exit 1; }

# The message of a failed firebase command: its output stays in the log.
die_with_log() { die "$*; details in $LOG (it may hold the project id: read it, then delete its folder)"; }

step_start() {
  if [[ -n ${CLAUDECODE:-} || -n ${AGENT_ROLE:-} || -n ${AGENT_GH_LOGIN:-} ]]; then
    die "refusing to run inside a Claude Code shell or a session preset"
  fi
  if [[ $# -eq 1 && $1 == "--dry-run" ]]; then
    DRY_RUN=1
  elif (( $# )); then
    die "$USAGE"
  fi
  type -P firebase >/dev/null 2>&1 || die "missing tool: firebase (install it with: brew install firebase-cli)"
  local tool
  for tool in git python3 curl; do
    type -P "$tool" >/dev/null 2>&1 || die "missing tool: $tool"
  done
}

step_checkout() {
  # Nothing is switched or pulled: the checkout is published as it is, or not at all.
  cd "$(dirname "${BASH_SOURCE[0]}")"
  git fetch origin || die "could not fetch origin"
  [[ $(git branch --show-current) == "main" ]] || die "the checkout is not on main"
  local dirty head
  dirty=$(git status --porcelain) || die "could not read the state of the working tree"
  [[ -z $dirty ]] || die "the working tree is not clean (untracked files included)"
  head=$(git rev-parse HEAD)
  [[ $head == "$(git rev-parse origin/main)" ]] \
    || die "main is not the same commit as origin/main (run: git pull --ff-only)"
  COMMIT=${head:0:12}
}

read_project() {
  source scripts/read-env.sh
  read_gcp_env "$PWD" prod || die "$ENV_ERROR"
  require_vars config/prod/gcp.env PROJECT_ID || die "$ENV_ERROR"
}

step_login() {
  local work
  work=$(mktemp -d "${TMPDIR:-/tmp}/website-deploy.XXXXXX")
  LOG="$work/firebase.log"
  firebase projects:list --non-interactive </dev/null >"$LOG" 2>&1 \
    || die_with_log "no working Firebase login (log in yourself: firebase login)"
}

step_build() {
  # Only for --dry-run: a deploy builds with the predeploy of firebase.json.
  say "Building the website..."
  python3 website/build.py || die "the build failed"
}

step_deploy() {
  say "Building and publishing commit ${COMMIT}..."
  ( cd website && firebase deploy --only hosting --project "$PROJECT_ID" --non-interactive ) \
    </dev/null >"$LOG" 2>&1 || die_with_log "the build or the deploy failed"
  say "Published commit: $COMMIT"
}

step_check() {
  local got
  got=$(curl -s -o /dev/null -w '%{http_code}' --max-time 60 "$ADDRESS") || got="curl-error"
  [[ $got == "200" ]] || die "the site is published, but $ADDRESS answered $got"
  say "$ADDRESS answers 200"
}

main() {
  step_start "$@"
  step_checkout
  read_project
  step_login
  if (( DRY_RUN )); then
    step_build
    say "Dry run: nothing was published."
  else
    step_deploy
  fi
  rm -rf "${LOG%/*}"
  if (( ! DRY_RUN )); then
    step_check
  fi
}

main "$@"
