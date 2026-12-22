#!/usr/bin/env bash
# Deploys one environment of the pipeline (dev or prod): builds the one step image
# (shared by the five steps) with Cloud Build, deploys the five step services, the
# workflow and the entry function, runs the checks and cleans up. On request it
# deploys the two services of the web page (#15, infra/ui.md). Run by the
# maintainer, in a terminal, for dev or prod; a worker session runs it for dev
# only, in agents' mode (set when AGENT_ROLE is set); see "Pipeline" in
# infra/pipeline.md and "GCP access of the sessions" in
# docs/maintainer-agent-workflow.md.
# Usage: ./pipeline-deploy.sh dev|prod [workflow] [entry] [digest-reader] [ui-api] [ui] [step:<name>]...
# With no part it deploys everything but the digest reader and the web page; with
# parts, only those. The web page parts, ui-api (the backend, deployed first) and
# ui, are deployed only when named, and only to dev. The script never turns IAP
# on or off. The digest reader (#151) is deployed only when named, and only to dev
# until its prod values are agreed; see infra/digest-reader.md.
#
# Agents' mode: dev only, never the digest reader; it refuses unless gcloud
# impersonates AGENT_SA and holds only the agents' Google account; it asks for no typed confirmation; it needs a clean
# checkout at origin/main (after a fetch, no switch and no pull); it never
# enables, disables or lists APIs; builds run as AGENT_SA with their source and
# logs under dev/build/ of the pipeline bucket, and the entry function's source
# deploy builds as AGENT_SA; it sets no invoker policy (no --allow-unauthenticated
# and no --no-allow-unauthenticated), so it updates only services that exist,
# except ui-api and ui, whose first deploy creates them, private.
#
# The script never logs in or out. It prints step names, statuses, exit codes,
# API names, the image tag (the commit) and the revision names, and nothing else.
set -euo pipefail
umask 077

# Everything is in functions, and main is called on the last line, so bash has
# read the whole file before it runs any of it (the pull below may replace it).

# A value inherited from the caller's environment must never become exported.
unset STEP_URL_EXTRACTION STEP_URL_REWRITE STEP_URL_AUDIO STEP_URL_MP3 STEP_URL_FEED

# Repository hooks and fsmonitor must not run during a deploy.
git() { command git -c core.hooksPath=/dev/null -c core.fsmonitor=false "$@"; }

STEP="start"
WORK=""
LOGDIR=""
SRC=""
CHANGING=0
CLEANUP_FAILED=0
AGENTS=0
PROJECT_ID=""
REGION=""
PIPELINE_BUCKET=""
FEED_BUCKET=""
IMAGE_REPO=""
COMMIT=""
ENVIRONMENT=""
MOCK_STEPS=""
REWRITE_MODEL=""
STEP_MAX_RETRIES=""
STEP_TIMEOUT_SECONDS=""
STEP_RETRY_WAIT_SECONDS=""
STEP_MAX_INSTANCES=""
STEP_CONCURRENCY=""
DAILY_EPISODE_LIMIT=""
DIGEST_MAX_ITEMS=""
NOTION_VERSION=""
TTS_VOICE=""
FEED_TOKEN_SECRET=""
API_SECRET_NAME=""
NOTION_TOKEN_SECRET=""
AGENT_SA=""
AGENT_GOOGLE_ACCOUNT=""
FEED_SA=""
STEP_SA=""
WORKFLOW_SA=""
ENTRY_SA=""
DIGEST_SA=""
UI_SA=""
UI_API_SA=""
P_NAME=""
P_VALUE=""
DIGEST_PARENT_PAGE_ID=""
DIGEST_TITLE_PREFIX=""
STEP_URL_EXTRACTION=""
STEP_URL_REWRITE=""
STEP_URL_AUDIO=""
STEP_URL_MP3=""
STEP_URL_FEED=""
BUILD_ARGS=()
INVOKER_ARGS=()
STEPS="extraction rewrite audio mp3 feed"
USAGE="usage: ./pipeline-deploy.sh dev|prod [workflow] [entry] [digest-reader] [ui-api] [ui] [step:extraction|step:rewrite|step:audio|step:mp3|step:feed]..."
# What to deploy: everything unless parts are given (see parse_parts).
SEL_STEPS=""
DEPLOY_WORKFLOW=0
DEPLOY_ENTRY=0
DEPLOY_DIGEST=0
DEPLOY_UI_API=0
DEPLOY_UI=0
# Cloud Build is needed to build the images and by the deploy from source.
NEED_BUILD_API=0
PROJECT_NUMBER=""
CHECK_FAILED=0

say() { printf '%s\n' "$*"; }
die() { printf 'deploy: %s\n' "$*" >&2; exit 1; }

# Progress lines: a counter, the local time and what is about to run; the
# command output that goes to a log file never reaches the terminal.
PROGRESS_N=0
PROGRESS_TOTAL=16 # set again by parse_parts for the selected work
PROGRESS_START=0
progress() {
  PROGRESS_N=$((PROGRESS_N + 1))
  PROGRESS_START=$SECONDS
  printf '[%d/%d %s] %s\n' "$PROGRESS_N" "$PROGRESS_TOTAL" "$(date '+%H:%M:%S')" "$*"
}
progress_done() { say "done in $((SECONDS - PROGRESS_START))s"; }

cleanup() {
  # Runs once, from the trap, after the first change to the project. In agents'
  # mode the builds use no bucket of their own: only the local source goes.
  STEP="cleanup"
  if (( ! AGENTS )); then
    PROGRESS_N=$((PROGRESS_TOTAL - 1))
    progress "Cleaning up: deleting the Cloud Build buckets (sources, regional sources, logs) (usually under 1 minute)..."
    # The buckets are deleted on every run that reached the build step. The
    # Cloud Build API stays enabled, and so does the run-sources bucket of the
    # functions deployed from source.
    if gcloud storage ls --project "$PROJECT_ID" "gs://${PROJECT_ID}_cloudbuild" >/dev/null 2>&1; then
      gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_ID}_cloudbuild" >/dev/null 2>&1 \
        || { say "cleanup: could not delete the Cloud Build bucket"; CLEANUP_FAILED=1; }
    fi
    if gcloud storage ls --project "$PROJECT_ID" "gs://${PROJECT_ID}_${REGION}_cloudbuild" >/dev/null 2>&1; then
      gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_ID}_${REGION}_cloudbuild" >/dev/null 2>&1 \
        || { say "cleanup: could not delete the regional Cloud Build bucket"; CLEANUP_FAILED=1; }
    fi
    # The regional logs bucket is named with the project number; it exists after a build.
    if [[ $PROJECT_NUMBER =~ ^[0-9]+$ ]]; then
      if gcloud storage ls --project "$PROJECT_ID" "gs://${PROJECT_NUMBER}-${REGION}-cloudbuild-logs" >/dev/null 2>&1; then
        gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${PROJECT_NUMBER}-${REGION}-cloudbuild-logs" >/dev/null 2>&1 \
          || { say "cleanup: could not delete the Cloud Build logs bucket"; CLEANUP_FAILED=1; }
      fi
    fi
    progress_done
  fi
  if [[ -n $SRC && -d $SRC ]]; then
    rm -rf "${SRC:?}"
  fi
}

on_exit() {
  local rc=$?
  trap - EXIT
  trap '' INT TERM HUP
  set +e
  if (( rc != 0 )) && [[ $STEP != "cleanup" ]]; then
    printf 'FAILED at step: %s (exit code %s)\n' "$STEP" "$rc" >&2
  fi
  if (( CHANGING )); then
    cleanup
    if (( CLEANUP_FAILED )) && (( rc == 0 )); then
      rc=1
      printf 'FAILED at step: cleanup; finish it by hand with the steps of "Pipeline" in infra/pipeline.md\n' >&2
    fi
  fi
  if (( rc == 0 )); then
    say "Total time: ${SECONDS}s"
  fi
  if [[ -n $WORK && -d $WORK ]]; then
    if (( rc == 0 )); then
      rm -rf "${WORK:?}"
    else
      printf 'Logs kept in %s (they may hold the project id and the service addresses: read them, then delete the folder)\n' "$WORK" >&2
    fi
  fi
  exit "$rc"
}

step_terminal() {
  STEP="terminal"
  if [[ -n ${AGENT_ROLE:-} ]]; then
    AGENTS=1
  elif [[ -n ${CLAUDECODE:-} || -n ${AGENT_GH_LOGIN:-} ]]; then
    die "refusing to run inside a Claude Code shell or a session preset"
  fi
  if (( ! AGENTS )); then
    if ! { : </dev/tty; } 2>/dev/null || [[ ! -t 0 || ! -t 1 ]]; then
      die "refusing to run without a terminal"
    fi
  fi
  local tool
  for tool in git gcloud; do
    type -P "$tool" >/dev/null 2>&1 || die "missing tool: $tool"
  done
  [[ ${1:-} == "dev" || ${1:-} == "prod" ]] || die "$USAGE"
  if (( AGENTS )); then
    [[ $1 == "dev" ]] || die "agents' mode deploys dev only"
  fi
  parse_parts "$@"
  if (( DEPLOY_UI_API || DEPLOY_UI )); then
    type -P curl >/dev/null 2>&1 || die "missing tool: curl"
  fi
}

parse_parts() {
  # Checks the parts before anything else runs; the first argument is the environment.
  local env=$1
  shift
  local part name count=0
  if (( $# == 0 )); then
    DEPLOY_WORKFLOW=1
    DEPLOY_ENTRY=1
    SEL_STEPS=$STEPS
  fi
  for part in "$@"; do
    case $part in
      workflow) DEPLOY_WORKFLOW=1 ;;
      entry) DEPLOY_ENTRY=1 ;;
      digest-reader)
        (( ! AGENTS )) || die "agents' mode never deploys the digest reader"
        [[ $env == "dev" ]] || die "the digest reader is deployed to dev only until the prod values are agreed (#151)"
        DEPLOY_DIGEST=1
        ;;
      ui-api | ui)
        [[ $env == "dev" ]] || die "the web page is deployed to dev only"
        if [[ $part == "ui" ]]; then DEPLOY_UI=1; else DEPLOY_UI_API=1; fi
        ;;
      step:*)
        name=${part#step:}
        [[ $name =~ ^[a-z0-9]+$ ]] || die "$USAGE"
        case " $STEPS " in *" $name "*) ;; *) die "$USAGE" ;; esac
        case " $SEL_STEPS " in *" $name "*) ;; *) SEL_STEPS="$SEL_STEPS $name" ;; esac
        ;;
      *) die "$USAGE" ;;
    esac
  done
  for name in $SEL_STEPS; do
    count=$((count + 1))
  done
  # Counter: the checks, the services (build and deploy each), the workflow, the
  # entry function, the digest reader and its job, the services of the web page
  # (build and deploy each) and, when Cloud Build is used by the maintainer, enabling and cleanup. Agents' mode touches no API and
  # reads no project number.
  PROGRESS_TOTAL=$((1 + 2 * count + DEPLOY_WORKFLOW + DEPLOY_ENTRY + 2 * DEPLOY_DIGEST + 2 * DEPLOY_UI_API + 2 * DEPLOY_UI))
  if (( ! AGENTS )); then
    if (( count > 0 || DEPLOY_ENTRY || DEPLOY_DIGEST || DEPLOY_UI_API || DEPLOY_UI )); then
      NEED_BUILD_API=1
      PROGRESS_TOTAL=$((PROGRESS_TOTAL + 2))
    fi
    if (( count > 0 || DEPLOY_UI_API || DEPLOY_UI )); then
      PROGRESS_TOTAL=$((PROGRESS_TOTAL + 1)) # reading the project number
    fi
  fi
}

step_confirm() {
  # Asked in the copy that actually runs, after the pull and the re-exec; the
  # marker of the pull never skips it. Agents' mode asks nothing: the session's
  # own decision is the confirmation.
  STEP="confirm"
  say "This run will: read gcp.env and config/$1.env as data, then deploy to the $1 environment:"
  if [[ -n $SEL_STEPS ]]; then
    local step real=""
    for step in $SEL_STEPS; do
      case ",$MOCK_STEPS," in *",$step,"*) ;; *) real="$real $step" ;; esac
    done
    say "  - the step services (one image built from this commit with Cloud Build):$SEL_STEPS"
    say "    real code (not in MOCK_STEPS):${real:- none}"
  fi
  if (( DEPLOY_WORKFLOW )); then
      say "  - the workflow"
  fi
  if (( DEPLOY_ENTRY )); then
      say "  - the entry function"
  fi
  if (( DEPLOY_DIGEST )); then
      say "  - the digest reader function and its daily scheduler job"
  fi
  if (( DEPLOY_UI_API )); then
      say "  - the backend of the web page"
  fi
  if (( DEPLOY_UI )); then
      say "  - the frontend of the web page"
  fi
  say "It then runs the checks."
  if (( AGENTS )); then
    say "It runs as the agents' account, and it never logs in or out of gcloud."
    return 0
  fi
  if (( NEED_BUILD_API )); then
    say "It then deletes the Cloud Build buckets."
  fi
  if [[ -n $SEL_STEPS ]] || (( DEPLOY_UI_API || DEPLOY_UI )); then
    say "It also deletes the Cloud Build logs bucket of the project."
  fi
  say "It never logs in or out of gcloud."
  local answer=""
  printf 'Type deploy to continue: '
  read -r answer </dev/tty || true
  [[ $answer == "deploy" ]] || die "not confirmed; nothing changed"
}

step_checkout() {
  STEP="checkout"
  local root
  root=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
  cd "$root"
  local dirty
  dirty=$(git status --porcelain) || die "could not read the state of the working tree"
  [[ -z $dirty ]] || die "the working tree is not clean (untracked files included)"
  if (( AGENTS )); then
    # No switch and no pull (they fail in a worktree): only reviewed code runs
    # with the runtime accounts.
    git fetch origin || die "could not fetch origin"
    [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "HEAD is not origin/main"
    return 0
  fi
  if [[ -n ${PIPELINE_DEPLOY_PULLED_AT:-} ]]; then
    [[ $(git rev-parse HEAD) == "$PIPELINE_DEPLOY_PULLED_AT" ]] || die "HEAD moved after the pull"
    [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "HEAD is not origin/main"
    return 0
  fi
  git switch main
  git pull --ff-only
  [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "local main is not the same commit as origin/main"
  PIPELINE_DEPLOY_PULLED_AT=$(git rev-parse HEAD)
  export PIPELINE_DEPLOY_PULLED_AT
  exec bash "$root/pipeline-deploy.sh" "$@"
}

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

read_setup() {
  # Reads gcp.env as data: NAME=value lines of known names, never sourced or executed.
  STEP="variables"
  local file="gcp.env" line value number=0
  # In a worktree the file is in the root of the main checkout: read it there.
  if [[ ! -f $file ]]; then
    local common
    common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || common=""
    if [[ -n $common && -f "$(dirname "$common")/gcp.env" ]]; then
      file="$(dirname "$common")/gcp.env"
    fi
  fi
  [[ -f $file ]] || die "gcp.env not found in the checkout root (copy gcp.example.env to it)"
  while IFS= read -r line || [[ -n $line ]]; do
    number=$((number + 1))
    [[ -z $line || $line == \#* ]] && continue
    parse_assignment "$line" || die "line $number of $file is not NAME=value (no export; double quotes only around a whole value)"
    value=$P_VALUE
    case $P_NAME in
      PROJECT_ID) [[ $value =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]] || die "PROJECT_ID in $file has an invalid form"; PROJECT_ID=$value ;;
      REGION) [[ $value =~ ^[a-z]+-[a-z]+[0-9]+$ ]] || die "REGION in $file has an invalid form"; REGION=$value ;;
      PIPELINE_BUCKET) [[ $value =~ ^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$ ]] || die "PIPELINE_BUCKET in $file has an invalid form"; PIPELINE_BUCKET=$value ;;
      BUCKET_NAME) [[ $value =~ ^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$ ]] || die "BUCKET_NAME in $file has an invalid form"; FEED_BUCKET=$value ;;
      # The Notion page id, with or without dashes.
      DIGEST_PARENT_PAGE_ID) value=${value//-/}; [[ $value =~ ^[0-9a-f]{32}$ ]] || die "DIGEST_PARENT_PAGE_ID in $file has an invalid form"; DIGEST_PARENT_PAGE_ID=$value ;;
      # Passed with the @ delimiter of --set-env-vars, so it may not hold one.
      DIGEST_TITLE_PREFIX) [[ -n $value && $value != *@* ]] || die "DIGEST_TITLE_PREFIX in $file is empty or holds @"; DIGEST_TITLE_PREFIX=$value ;;
      # The runbook of the agents' access uses it; agents' mode compares it with the active gcloud account and never prints it.
      AGENT_GOOGLE_ACCOUNT) AGENT_GOOGLE_ACCOUNT=$value ;;
      *) die "line $number of $file sets $P_NAME, which is not a variable of gcp.example.env" ;;
    esac
  done <"$file"
  [[ -n $PROJECT_ID ]] || die "PROJECT_ID is missing or empty in $file"
  [[ -n $REGION ]] || die "REGION is missing or empty in $file"
  [[ -n $PIPELINE_BUCKET ]] || die "PIPELINE_BUCKET is missing or empty in $file"
  [[ -n $FEED_BUCKET ]] || die "BUCKET_NAME is missing or empty in $file"
  if (( DEPLOY_DIGEST )); then
    [[ -n $DIGEST_PARENT_PAGE_ID ]] || die "DIGEST_PARENT_PAGE_ID is missing or empty in $file"
    [[ -n $DIGEST_TITLE_PREFIX ]] || die "DIGEST_TITLE_PREFIX is missing or empty in $file"
  fi
  IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast"
}

read_config() {
  # Reads config/<environment>.env as data: NAME=value lines of known names.
  STEP="config"
  local file="config/$1.env" line name value number=0
  local account_pattern='^[a-z][a-z0-9-]{4,28}[a-z0-9]$' secret_pattern='^[a-z][a-z0-9-]{4,98}[a-z0-9]$'
  [[ -f $file ]] || die "$file not found"
  while IFS= read -r line || [[ -n $line ]]; do
    number=$((number + 1))
    [[ -z $line || $line == \#* ]] && continue
    parse_assignment "$line" || die "line $number of $file is not NAME=value (no export; double quotes only around a whole value)"
    name=$P_NAME
    value=$P_VALUE
    case $name in
      # The channel title belongs to the feed service: gcp-deploy.sh reads it.
      FEED_TITLE) [[ $value =~ ^[A-Za-z0-9\ ()_-]+$ ]] || die "FEED_TITLE in $file has an invalid form" ;;
      ENVIRONMENT | MOCK_STEPS | STEP_MAX_RETRIES | STEP_TIMEOUT_SECONDS | STEP_RETRY_WAIT_SECONDS | STEP_MAX_INSTANCES | STEP_CONCURRENCY | DAILY_EPISODE_LIMIT | TTS_VOICE | DIGEST_MAX_ITEMS | NOTION_VERSION)
        [[ $value =~ ^[A-Za-z0-9,_-]*$ ]] || die "$name in $file has an invalid form"
        printf -v "$name" '%s' "$value"
        ;;
      # A model id has dots: REWRITE_MODEL has a pattern of its own.
      REWRITE_MODEL) [[ $value =~ ^[a-z0-9][a-z0-9.-]{0,63}$ ]] || die "REWRITE_MODEL in $file has an invalid form"; REWRITE_MODEL=$value ;;
      # Names of secrets and service accounts (short names, no project id).
      FEED_TOKEN_SECRET | API_SECRET_NAME | NOTION_TOKEN_SECRET)
        [[ $value =~ $secret_pattern ]] || die "$name in $file has an invalid form (lower-case letters, digits and hyphens)"
        printf -v "$name" '%s' "$value"
        ;;
      FEED_SA | STEP_SA | WORKFLOW_SA | ENTRY_SA | DIGEST_SA | UI_SA | UI_API_SA | AGENT_SA)
        [[ $value =~ $account_pattern ]] || die "$name in $file has an invalid form (lower-case letters, digits and hyphens)"
        printf -v "$name" '%s' "$value"
        ;;
      *) die "line $number of $file sets $name, which is not a known variable" ;;
    esac
  done <"$file"
  [[ $ENVIRONMENT == "$1" ]] || die "ENVIRONMENT in $file is not $1"
  local required
  for required in STEP_MAX_RETRIES STEP_TIMEOUT_SECONDS STEP_RETRY_WAIT_SECONDS STEP_MAX_INSTANCES STEP_CONCURRENCY DAILY_EPISODE_LIMIT TTS_VOICE REWRITE_MODEL DIGEST_MAX_ITEMS NOTION_VERSION API_SECRET_NAME NOTION_TOKEN_SECRET STEP_SA WORKFLOW_SA ENTRY_SA DIGEST_SA UI_SA UI_API_SA; do
    [[ -n ${!required} ]] || die "$required is missing in $file"
  done
  [[ $DAILY_EPISODE_LIMIT =~ ^[1-9][0-9]*$ ]] || die "DAILY_EPISODE_LIMIT in $file is not a positive integer"
  [[ $DIGEST_MAX_ITEMS =~ ^[1-9][0-9]*$ ]] || die "DIGEST_MAX_ITEMS in $file is not a positive integer"
  # Only dev has AGENT_SA, the account of the worker sessions.
  if (( AGENTS )); then
    [[ -n $AGENT_SA ]] || die "AGENT_SA is missing in $file"
  fi
}

step_account() {
  STEP="account"
  local active adc impersonated
  if (( AGENTS )); then
    # The agents' account is the only identity this mode uses.
    impersonated=$(gcloud config get auth/impersonate_service_account 2>/dev/null || true)
    [[ $impersonated == "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" ]] \
      || die "gcloud does not impersonate the agents' account"
    # The login of the agents' configuration must be the agents' Google account, and only that.
    [[ -n $AGENT_GOOGLE_ACCOUNT ]] || die "AGENT_GOOGLE_ACCOUNT is empty in gcp.env"
    # Every credentialed account of the configuration, not only the active one: exactly one, the agents' account.
    active=$(gcloud auth list --format='value(account)' 2>/dev/null || true)
    [[ $active == "$AGENT_GOOGLE_ACCOUNT" ]] || die "the gcloud configuration does not hold the agents' Google account alone"
  else
    active=$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null || true)
    [[ -n $active ]] || die "no active gcloud account: log in by hand first"
    adc="$HOME/.config/gcloud/application_default_credentials.json"
    [[ ! -e $adc ]] || die "application default credentials exist in the default configuration ~/.config/gcloud, where sessions find them; remove them first"
  fi
  WORK=$(mktemp -d "${TMPDIR:-/tmp}/pipeline-deploy.XXXXXX")
  LOGDIR="$WORK/logs"
  SRC="$WORK/src"
  mkdir -p "$LOGDIR" "$SRC"
}

step_build() {
  STEP="build"
  # Agents' mode never touches the APIs: Cloud Build stays enabled (setup step 3
  # of infra/agents-access.md). Builds run as the agents' account, with their
  # source and logs under dev/build/ of the pipeline bucket.
  BUILD_ARGS=()
  if (( AGENTS )); then
    CHANGING=1
    BUILD_ARGS=(
      --service-account "projects/${PROJECT_ID}/serviceAccounts/${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"
      --gcs-source-staging-dir "gs://${PIPELINE_BUCKET}/dev/build/source"
      --gcs-log-dir "gs://${PIPELINE_BUCKET}/dev/build/logs"
    )
  fi
  if (( NEED_BUILD_API )); then
    CHANGING=1
    progress "Enabling the Cloud Build API (usually under 1 minute)..."
    gcloud services enable cloudbuild.googleapis.com --project "$PROJECT_ID" >/dev/null 2>&1 \
      || die "could not enable the Cloud Build API"
    progress_done
  fi
  if { [[ -n $SEL_STEPS ]] || (( DEPLOY_UI_API || DEPLOY_UI )); } && (( ! AGENTS )); then
    progress "Reading the project number (a few seconds)..."
    local number
    number=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)' 2>/dev/null) \
      || die "could not read the project number"
    [[ $number =~ ^[0-9]+$ ]] || die "the project number has an invalid form"
    PROJECT_NUMBER=$number
    progress_done
  fi
  COMMIT=$(git rev-parse --short=12 HEAD)
  ( umask 022; git archive HEAD | tar -x -C "$SRC" )
  # One image for every step: the step is chosen at deploy time with the variable STEP.
  if [[ -n $SEL_STEPS ]]; then
    progress "Building image linkcast-pipeline:${COMMIT} (usually 1-2 minutes)..."
    build_image "_IMAGE=${IMAGE_REPO}/linkcast-pipeline:${COMMIT}" src/linkcast/pipeline/cloudbuild.yaml build.log
    progress_done
  fi
  # One recipe for the two services of the web page, one image each.
  if (( DEPLOY_UI_API )); then
    progress "Building image linkcast-ui-api:${COMMIT} (usually 1-2 minutes)..."
    build_image "_IMAGE=${IMAGE_REPO}/linkcast-ui-api:${COMMIT},_SERVICE=backend" src/linkcast/ui/cloudbuild.yaml build-ui-api.log
    progress_done
  fi
  if (( DEPLOY_UI )); then
    progress "Building image linkcast-ui:${COMMIT} (usually 1-2 minutes)..."
    build_image "_IMAGE=${IMAGE_REPO}/linkcast-ui:${COMMIT},_SERVICE=frontend" src/linkcast/ui/cloudbuild.yaml build-ui.log
    progress_done
  fi
}

build_image() {
  # One build with Cloud Build: the substitutions, the configuration and the log.
  local substitutions=$1 config=$2 log="$LOGDIR/$3" attempts=0
  say "log: $log"
  while true; do
    if gcloud builds submit "$SRC" --config "$SRC/$config" \
      --substitutions="$substitutions" \
      --region "$REGION" --project "$PROJECT_ID" ${BUILD_ARGS[@]+"${BUILD_ARGS[@]}"} >"$log" 2>&1; then
      break
    fi
    if grep -q 'PERMISSION_DENIED' "$log" && (( attempts < 3 )); then
      attempts=$((attempts + 1))
      say "build: PERMISSION_DENIED right after enabling the API; retry $attempts of 3 in 60 seconds"
      sleep 60
    else
      die "the build of the image failed"
    fi
  done
}

service_url() {
  local url
  url=$(gcloud run services describe "$1" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(status.url)' 2>/dev/null) || die "could not read the address of $1"
  [[ -n $url ]] || die "the address of $1 is empty"
  printf '%s' "$url"
}

check_closed() {
  # A request with no sign-in must not get in: the service and the path to call.
  local url code
  url=$(service_url "$1")
  code=$(curl -s -o /dev/null -m 60 -w '%{http_code}' "${url}$2") || die "could not call $1"
  [[ $code != 2* ]] || die "$1 answers a request with no sign-in"
  say "check ok: $1 refuses a request with no sign-in ($code)"
}

deploy_ui_service() {
  # One service of the web page: ui or ui-api, its account, a path to call, then its own settings.
  # The invoker policy and IAP are the maintainer's (infra/ui.md): nothing here names IAP.
  local part=$1 account=$2 path=$3 name="linkcast-$1-${ENVIRONMENT}"
  shift 3
  progress "Deploying the service $name (usually 1-2 minutes)..."
  say "log: $LOGDIR/deploy-$part.log"
  gcloud run deploy "$name" \
    --image="${IMAGE_REPO}/linkcast-${part}:${COMMIT}" \
    --region="$REGION" --project "$PROJECT_ID" \
    --service-account="${account}@${PROJECT_ID}.iam.gserviceaccount.com" \
    ${INVOKER_ARGS[@]+"${INVOKER_ARGS[@]}"} "$@" \
    --timeout=300 \
    --min-instances=0 --max-instances=1 --max=1 --concurrency=8 \
    --memory=512Mi --cpu=1 --cpu-throttling \
    </dev/null >"$LOGDIR/deploy-$part.log" 2>&1 || die "the deploy of $name failed"
  check_live_maxima "$name" 1
  check_closed "$name" "$path"
  progress_done
}

fill_missing_urls() {
  # The workflow needs the address of every step service: read those this run did not deploy.
  local step upper var url
  for step in $STEPS; do
    upper=$(printf '%s' "$step" | tr 'a-z' 'A-Z')
    var="STEP_URL_${upper}"
    if [[ -z ${!var} ]]; then
      url=$(gcloud run services describe "linkcast-step-${step}-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" \
        --format='value(status.url)' 2>/dev/null) || die "could not read the address of the $step service"
      [[ -n $url ]] || die "the address of the $step service is empty"
      printf -v "$var" '%s' "$url"
    fi
  done
}

check_live_maxima() {
  # #174: read back both maxima of a service, the one of the live revision
  # (--max-instances) and the one of the service (--max), and die on a mismatch.
  local name=$1 want=$2 revision_max service_max
  revision_max=$(gcloud run services describe "$name" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale")' 2>/dev/null) \
    || die "could not read the live maximum of instances of $name"
  service_max=$(gcloud run services describe "$name" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(metadata.annotations."run.googleapis.com/maxScale")' 2>/dev/null) \
    || die "could not read the live service maximum of instances of $name"
  [[ $revision_max == "$want" ]] || die "the live maximum of instances of $name is not $want"
  [[ $service_max == "$want" ]] || die "the live service maximum of instances of $name is not $want"
}

step_deploy() {
  STEP="deploy"
  local step url concurrency
  # The invoker policy is the maintainer's: agents' mode sets none, so it
  # updates only services that exist, except ui-api and ui, whose first deploy
  # creates them, private.
  local entry_invoker_args=("--allow-unauthenticated") entry_build_args=()
  INVOKER_ARGS=()
  if (( AGENTS )); then
    entry_invoker_args=()
    entry_build_args=(--build-service-account "projects/${PROJECT_ID}/serviceAccounts/${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com")
  else
    INVOKER_ARGS=("--no-allow-unauthenticated")
  fi
  for step in $SEL_STEPS; do
    progress "Deploying the service linkcast-step-${step}-${ENVIRONMENT} and reading it back (usually 1-2 minutes)..."
    say "log: $LOGDIR/deploy-${step}.log"
    gcloud run deploy "linkcast-step-${step}-${ENVIRONMENT}" \
      --image="${IMAGE_REPO}/linkcast-pipeline:${COMMIT}" \
      --region="$REGION" --project "$PROJECT_ID" \
      --service-account="${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      ${INVOKER_ARGS[@]+"${INVOKER_ARGS[@]}"} \
      --set-env-vars="^@^STEP=${step}@ENVIRONMENT=${ENVIRONMENT}@MOCK_STEPS=${MOCK_STEPS}@PIPELINE_BUCKET=${PIPELINE_BUCKET}@FEED_BUCKET=${FEED_BUCKET}@TTS_VOICE=${TTS_VOICE}@REWRITE_MODEL=${REWRITE_MODEL}@GOOGLE_CLOUD_PROJECT=${PROJECT_ID}" \
      --timeout=600 \
      --min-instances=0 --max-instances="$STEP_MAX_INSTANCES" --max="$STEP_MAX_INSTANCES" --concurrency="$STEP_CONCURRENCY" \
      --memory=512Mi --cpu=1 --cpu-throttling \
      </dev/null >"$LOGDIR/deploy-${step}.log" 2>&1 || die "the deploy of the $step service failed"
    url=$(gcloud run services describe "linkcast-step-${step}-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" \
      --format='value(status.url)' 2>/dev/null) || die "could not read the address of the $step service"
    [[ -n $url ]] || die "the address of the $step service is empty"
    case $step in
      extraction) STEP_URL_EXTRACTION=$url ;;
      rewrite) STEP_URL_REWRITE=$url ;;
      audio) STEP_URL_AUDIO=$url ;;
      mp3) STEP_URL_MP3=$url ;;
      feed) STEP_URL_FEED=$url ;;
    esac
    check_live_maxima "linkcast-step-${step}-${ENVIRONMENT}" "$STEP_MAX_INSTANCES"
    concurrency=$(gcloud run services describe "linkcast-step-${step}-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" \
      --format='value(spec.template.spec.containerConcurrency)' 2>/dev/null) \
      || die "could not read the live concurrency of $step"
    [[ $concurrency == "$STEP_CONCURRENCY" ]] || die "the live concurrency of $step is not $STEP_CONCURRENCY"
    progress_done
  done

  if (( DEPLOY_WORKFLOW )); then
    progress "Deploying the workflow linkcast-episode-${ENVIRONMENT} (usually under 1 minute)..."
    fill_missing_urls
    say "log: $LOGDIR/deploy-workflow.log"
    gcloud workflows deploy "linkcast-episode-${ENVIRONMENT}" \
      --source="$SRC/src/linkcast/pipeline/workflow.yaml" \
      --location="$REGION" --project "$PROJECT_ID" \
      --service-account="${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      --set-env-vars="ENVIRONMENT=${ENVIRONMENT},PIPELINE_BUCKET=${PIPELINE_BUCKET},STEP_MAX_RETRIES=${STEP_MAX_RETRIES},STEP_TIMEOUT_SECONDS=${STEP_TIMEOUT_SECONDS},STEP_RETRY_WAIT_SECONDS=${STEP_RETRY_WAIT_SECONDS},STEP_URL_EXTRACTION=${STEP_URL_EXTRACTION},STEP_URL_REWRITE=${STEP_URL_REWRITE},STEP_URL_AUDIO=${STEP_URL_AUDIO},STEP_URL_MP3=${STEP_URL_MP3},STEP_URL_FEED=${STEP_URL_FEED}" \
      </dev/null >"$LOGDIR/deploy-workflow.log" 2>&1 || die "the deploy of the workflow failed"
    progress_done
  fi

  if (( DEPLOY_ENTRY )); then
    progress "Deploying the entry function linkcast-entry-${ENVIRONMENT} from source (usually 2-4 minutes)..."
    say "log: $LOGDIR/deploy-entry.log"
    # The entry is a Cloud Run function deployed from source: no image of ours.
    # One request at a time, on one instance, so the daily counter of #14 serves
    # a flood of calls, rejected ones included, one after the other.
    # It is public: the function itself checks the API token of its environment,
    # which Cloud Run reads from Secret Manager as API_SECRET (#3). Only the
    # secret of this environment is given to it.
    gcloud run deploy "linkcast-entry-${ENVIRONMENT}" \
      --source "$SRC/src/linkcast/pipeline/entry" --function entry --base-image python313 \
      --region="$REGION" --project "$PROJECT_ID" \
      --service-account="${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      ${entry_invoker_args[@]+"${entry_invoker_args[@]}"} ${entry_build_args[@]+"${entry_build_args[@]}"} \
      --set-secrets="API_SECRET=${API_SECRET_NAME}:latest" \
      --set-env-vars="WORKFLOW=projects/${PROJECT_ID}/locations/${REGION}/workflows/linkcast-episode-${ENVIRONMENT},ENVIRONMENT=${ENVIRONMENT},DAILY_EPISODE_LIMIT=${DAILY_EPISODE_LIMIT},DIGEST_MAX_ITEMS=${DIGEST_MAX_ITEMS}" \
      --min-instances=0 --max-instances=1 --max=1 --concurrency=1 \
      </dev/null >"$LOGDIR/deploy-entry.log" 2>&1 || die "the deploy of the entry function failed"
    check_live_maxima "linkcast-entry-${ENVIRONMENT}" 1
    progress_done
  fi

  if (( DEPLOY_DIGEST )); then
    progress "Deploying the digest reader linkcast-digest-reader-${ENVIRONMENT} from source (usually 2-4 minutes)..."
    say "log: $LOGDIR/deploy-digest-reader.log"
    # Private (#151): only its own account, through the scheduler job, may call
    # it (the run.invoker grant of infra/digest-reader.md). One run at a time.
    # It reads the Notion token of its environment as NOTION_TOKEN.
    gcloud run deploy "linkcast-digest-reader-${ENVIRONMENT}" \
      --source "$SRC/src/linkcast/pipeline/digest_reader" --function digest_reader --base-image python313 \
      --region="$REGION" --project "$PROJECT_ID" \
      --service-account="${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      --no-allow-unauthenticated \
      --set-secrets="NOTION_TOKEN=${NOTION_TOKEN_SECRET}:latest" \
      --set-env-vars="^@^WORKFLOW=projects/${PROJECT_ID}/locations/${REGION}/workflows/linkcast-episode-${ENVIRONMENT}@ENVIRONMENT=${ENVIRONMENT}@DIGEST_MAX_ITEMS=${DIGEST_MAX_ITEMS}@NOTION_VERSION=${NOTION_VERSION}@DIGEST_PARENT_PAGE_ID=${DIGEST_PARENT_PAGE_ID}@DIGEST_TITLE_PREFIX=${DIGEST_TITLE_PREFIX}" \
      --timeout=300 \
      --min-instances=0 --max-instances=1 --max=1 --concurrency=1 \
      </dev/null >"$LOGDIR/deploy-digest-reader.log" 2>&1 || die "the deploy of the digest reader failed"
    url=$(gcloud run services describe "linkcast-digest-reader-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" \
      --format='value(status.url)' 2>/dev/null) || die "could not read the address of the digest reader"
    [[ -n $url ]] || die "the address of the digest reader is empty"
    check_live_maxima "linkcast-digest-reader-${ENVIRONMENT}" 1
    progress_done

    progress "Creating or updating the scheduler job linkcast-digest-reader-${ENVIRONMENT} (a few seconds)..."
    say "log: $LOGDIR/scheduler-digest-reader.log"
    # Every day at 08:30 in Rome (the digest is written at about 07:46), with an
    # OIDC token of the reader's account and no retries: a missed day is run
    # again by hand (infra/digest-reader.md).
    local action
    action=create
    if gcloud scheduler jobs describe "linkcast-digest-reader-${ENVIRONMENT}" --location="$REGION" --project "$PROJECT_ID" \
      >/dev/null 2>&1; then
      action=update
    fi
    gcloud scheduler jobs "$action" http "linkcast-digest-reader-${ENVIRONMENT}" \
      --location="$REGION" --project "$PROJECT_ID" \
      --schedule="30 8 * * *" --time-zone="Europe/Rome" \
      --uri="$url" --http-method=POST \
      --oidc-service-account-email="${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      --oidc-token-audience="$url" \
      --max-retry-attempts=0 --attempt-deadline=320s \
      </dev/null >"$LOGDIR/scheduler-digest-reader.log" 2>&1 || die "the $action of the scheduler job failed"
    progress_done
  fi

  # The backend goes first: the frontend reads its address.
  if (( DEPLOY_UI_API )); then
    local entry_url
    entry_url=$(service_url "linkcast-entry-${ENVIRONMENT}")
    deploy_ui_service ui-api "$UI_API_SA" /links \
      --set-secrets="API_SECRET=${API_SECRET_NAME}:latest" \
      --set-env-vars="^@^ENVIRONMENT=${ENVIRONMENT}@PIPELINE_BUCKET=${PIPELINE_BUCKET}@FEED_BUCKET=${FEED_BUCKET}@ENTRY_URL=${entry_url}@DAILY_EPISODE_LIMIT=${DAILY_EPISODE_LIMIT}@GOOGLE_CLOUD_PROJECT=${PROJECT_ID}"
  fi
  if (( DEPLOY_UI )); then
    local api_url description
    api_url=$(service_url "linkcast-ui-api-${ENVIRONMENT}")
    deploy_ui_service ui "$UI_SA" / \
      --set-env-vars="^@^ENVIRONMENT=${ENVIRONMENT}@API_URL=${api_url}"
    description=$(gcloud run services describe "linkcast-ui-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" 2>/dev/null) \
      || die "could not read the frontend"
    if [[ $description == *"Iap Enabled: true"* ]]; then
      say "IAP is on for the frontend"
    else
      say "IAP is off for the frontend: see infra/ui.md"
    fi
  fi
}

step_checks() {
  STEP="checks"
  local step state
  progress "Running the checks (a few seconds)..."
  for step in $SEL_STEPS; do
    gcloud run services describe "linkcast-step-${step}-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" \
      --format='value(status.url)' >/dev/null 2>&1 || { say "check FAILED: the $step service is missing"; CHECK_FAILED=1; }
  done
  state=$(gcloud workflows describe "linkcast-episode-${ENVIRONMENT}" --location "$REGION" --project "$PROJECT_ID" \
    --format='value(state)' 2>/dev/null) || state="unknown"
  if [[ $state == "ACTIVE" ]]; then
    say "check ok: the workflow is active"
  elif (( DEPLOY_WORKFLOW )) || [[ $state != "unknown" ]]; then
    say "check FAILED: the workflow is $state"
    CHECK_FAILED=1
  fi
  if (( DEPLOY_DIGEST )); then
    state=$(gcloud scheduler jobs describe "linkcast-digest-reader-${ENVIRONMENT}" --location="$REGION" --project "$PROJECT_ID" \
      --format='value(state)' 2>/dev/null) || state="unknown"
    if [[ $state == "ENABLED" ]]; then
      say "check ok: the scheduler job of the digest reader is enabled"
    else
      say "check FAILED: the scheduler job of the digest reader is $state"
      CHECK_FAILED=1
    fi
  fi
  progress_done
  (( CHECK_FAILED == 0 )) || die "a check failed"
}

step_result() {
  STEP="result"
  say "Deployed environment: $ENVIRONMENT"
  say "Image tag: $COMMIT"
}

main() {
  trap on_exit EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  step_terminal "$@"
  step_checkout "$@"
  read_config "$1"
  step_confirm "$@"
  read_setup
  step_account
  step_build
  step_deploy
  step_checks
  step_result
}

main "$@"
