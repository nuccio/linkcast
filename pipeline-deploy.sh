#!/usr/bin/env bash
# Deploys one environment of the pipeline (dev or prod): builds the one step image
# (shared by the five steps) and the image of the entry with Cloud Build, deploys the
# five step services, the workflow and the entry function, runs the checks and cleans
# up. On request it deploys the two services of the web page (#15, infra/ui.md). Run by the
# maintainer, in a terminal, for dev or prod; a worker session runs it for dev
# only, in agents' mode (set when AGENT_ROLE is set); see "Pipeline" in
# infra/pipeline.md and "GCP access of the sessions" in
# docs/maintainer-agent-workflow.md.
# Usage: ./pipeline-deploy.sh --env dev|prod [--branch <name>] [workflow] [entry] [ui-api] [ui] [step:<name>]...
# The value of --env alone decides which files are read: config/<env>/app.env and
# config/<env>/gcp.env, as data (scripts/read-env.sh). Values of the shell are
# never used.
# With no part it deploys everything but the web page; with parts, only those. The
# web page parts, ui-api (the backend, deployed first) and ui, are deployed only
# when named. The script never turns IAP on or off. For prod it also sets the
# roles/run.invoker grants between the services and, after the page, gives the
# backend its address (infra/prod-deploy.md).
#
# Agents' mode: dev only; it refuses unless gcloud impersonates AGENT_SA and holds
# only the agents' Google account; it asks for no typed confirmation; it needs a clean
# checkout at origin/main (after a fetch, no switch and no pull) or, with
# --branch <name>, at the pushed commit of that branch (check_branch, #327); it never
# enables, disables or lists APIs; builds run as AGENT_SA with their source and
# logs under dev/build/ of the pipeline bucket; it sets no invoker policy (no
# --allow-unauthenticated and no --no-allow-unauthenticated), so it updates only services that exist,
# except ui-api and ui, whose first deploy creates them, private.
#
# The workflow and the entry function get the commit as the label "commit".
#
# The script never logs in or out. It prints step names, statuses, exit codes,
# API names, the branch and the files of a refusal, the image tag (the commit) and
# the revision names, and nothing else.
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
CANCELLED=0
AGENTS=0
PROJECT_ID=""
REGION=""
PIPELINE_BUCKET=""
FEED_BUCKET=""
IMAGE_REPO=""
COMMIT=""
ENVIRONMENT=""
BRANCH=""
MOCK_STEPS=""
REWRITE_MODEL=""
STEP_MAX_RETRIES=""
STEP_TIMEOUT_SECONDS=""
STEP_RETRY_WAIT_SECONDS=""
STEP_MAX_INSTANCES=""
STEP_CONCURRENCY=""
DAILY_EPISODE_LIMIT=""
DIGEST_MAX_ITEMS=""
TTS_VOICE=""
FEED_TOKEN_SECRET=""
API_SECRET_NAME=""
AGENT_SA=""
AGENT_GOOGLE_ACCOUNT=""
FEED_SA=""
STEP_SA=""
WORKFLOW_SA=""
ENTRY_SA=""
UI_SA=""
UI_API_SA=""
STEP_URL_EXTRACTION=""
STEP_URL_REWRITE=""
STEP_URL_AUDIO=""
STEP_URL_MP3=""
STEP_URL_FEED=""
BUILD_ARGS=()
INVOKER_ARGS=()
STEPS="extraction rewrite audio mp3 feed"
USAGE="usage: ./pipeline-deploy.sh --env dev|prod [--branch <name>] [workflow] [entry] [ui-api] [ui] [step:extraction|step:rewrite|step:audio|step:mp3|step:feed]..."
# What to deploy: everything unless parts are given (see parse_parts).
SEL_STEPS=""
DEPLOY_WORKFLOW=0
DEPLOY_ENTRY=0
DEPLOY_UI_API=0
DEPLOY_UI=0
# Cloud Build is needed to build the images.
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
    # Cloud Build API stays enabled.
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
  if (( rc != 0 && ! CANCELLED )) && [[ $STEP != "cleanup" ]]; then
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
  parse_args "$@"
  if (( DEPLOY_UI_API || DEPLOY_UI )); then
    type -P curl >/dev/null 2>&1 || die "missing tool: curl"
  fi
}

parse_args() {
  # The one form: --env dev or --env prod, then the parts; a worker session may
  # add --branch <name> before the parts, for dev only (#327).
  [[ $# -ge 2 && $1 == "--env" && ( $2 == "dev" || $2 == "prod" ) ]] || die "$USAGE"
  ENVIRONMENT=$2
  shift 2
  if (( AGENTS )); then
    [[ $ENVIRONMENT == "dev" ]] || die "agents' mode deploys dev only"
  fi
  if [[ ${1:-} == "--branch" ]]; then
    (( AGENTS )) || die "--branch is for a worker session, for dev only"
    # No leading "-", so a name is never an option of git.
    [[ ${2:-} =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || die "$USAGE"
    BRANCH=$2
    shift 2
  fi
  parse_parts "$@"
}

parse_parts() {
  # Checks the parts before anything else runs.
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
      ui-api | ui)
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
  # Counter: the checks, the steps (one build for all of them and one deploy for
  # each), the workflow, the entry function (build and deploy), the services of the
  # web page (build and deploy each) and, when Cloud Build is used by the
  # maintainer, enabling, reading the project number and cleanup. Agents' mode
  # touches no API and reads no project number.
  PROGRESS_TOTAL=$((1 + (count > 0) + count + DEPLOY_WORKFLOW + 2 * DEPLOY_ENTRY + 2 * DEPLOY_UI_API + 2 * DEPLOY_UI))
  if (( ! AGENTS )); then
    if (( count > 0 || DEPLOY_ENTRY || DEPLOY_UI_API || DEPLOY_UI )); then
      NEED_BUILD_API=1
      PROGRESS_TOTAL=$((PROGRESS_TOTAL + 3))
    fi
  fi
}

step_confirm() {
  # Asked in the copy that actually runs, after the pull and the re-exec; the
  # marker of the pull never skips it. Agents' mode asks nothing: the session's
  # own decision is the confirmation.
  STEP="confirm"
  say "This run will: read config/${ENVIRONMENT}/gcp.env and config/${ENVIRONMENT}/app.env as data, then deploy to the $ENVIRONMENT environment:"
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
      say "  - the entry function (its own image, built from this commit with Cloud Build)"
  fi
  if (( DEPLOY_UI_API )); then
      say "  - the backend of the web page"
  fi
  if (( DEPLOY_UI )); then
      say "  - the frontend of the web page"
  fi
  if [[ $ENVIRONMENT == "prod" ]]; then
    say "It sets the grants by which these services call each other (roles/run.invoker on each service)."
  fi
  say "It then runs the checks."
  if (( AGENTS )); then
    say "It runs as the agents' account, and it never logs in or out of gcloud."
    return 0
  fi
  if (( NEED_BUILD_API )); then
    say "It then deletes the Cloud Build buckets."
  fi
  if [[ -n $SEL_STEPS ]] || (( DEPLOY_ENTRY || DEPLOY_UI_API || DEPLOY_UI )); then
    say "It also deletes the Cloud Build logs bucket of the project."
  fi
  say "It never logs in or out of gcloud."
  local answer
  while true; do
    printf 'Type deploy to continue, or press Enter to cancel: '
    # The end of the input (Ctrl+D) cancels too, so the loop always ends.
    read -r answer </dev/tty || { answer=""; say ""; }
    [[ $answer == "deploy" ]] && break
    if [[ -z $answer ]]; then
      CANCELLED=1
      say "Cancelled: nothing has changed."
      exit 1
    fi
    say "That is not deploy: nothing has changed."
  done
}

check_branch() {
  # --branch (#327): HEAD is the pushed commit of the branch, read from origin now,
  # it holds the latest main, and it changes none of the files that are deployed
  # only after the merge. The script that runs is the branch's own copy: these
  # checks catch mistakes, they are not a guard.
  local ref="refs/heads/$BRANCH" pushed files
  pushed=$(git ls-remote origin "$ref") || die "could not fetch origin"
  [[ -n $pushed ]] || die "branch $BRANCH is not on origin"
  [[ $pushed == "$(git rev-parse HEAD)"$'\t'"$ref" ]] || die "HEAD is not the pushed commit of $BRANCH"
  git merge-base --is-ancestor origin/main HEAD || die "$BRANCH does not hold the latest origin/main"
  files=$(git diff --name-only --no-renames origin/main HEAD -- gcp-deploy.sh pipeline-deploy.sh \
    scripts/read-env.sh src/linkcast/pipeline/step_runs.schema.json) || die "could not compare $BRANCH with origin/main"
  [[ -z $files ]] || die "never deployed from a branch: ${files//$'\n'/ }"
  say "Deploying the branch $BRANCH at commit $(git rev-parse --short=12 HEAD), not origin/main"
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
    if [[ -n $BRANCH ]]; then
      check_branch
    else
      [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "HEAD is not origin/main"
    fi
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

read_setup() {
  # Reads config/<environment>/gcp.env as data, never sourced or executed.
  STEP="variables"
  local file="config/${ENVIRONMENT}/gcp.env"
  read_gcp_env "$PWD" "$ENVIRONMENT" || die "$ENV_ERROR"
  require_vars "$file" PROJECT_ID REGION PIPELINE_BUCKET BUCKET_NAME || die "$ENV_ERROR"
  FEED_BUCKET=$BUCKET_NAME
  IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast"
}

read_config() {
  # Reads config/<environment>/app.env as data. The reader comes from the
  # checkout that step_checkout verified.
  STEP="config"
  local file="config/${ENVIRONMENT}/app.env"
  source scripts/read-env.sh
  read_app_env "$PWD" "$ENVIRONMENT" || die "$ENV_ERROR"
  require_vars "$file" STEP_MAX_RETRIES STEP_TIMEOUT_SECONDS STEP_RETRY_WAIT_SECONDS STEP_MAX_INSTANCES \
    STEP_CONCURRENCY DAILY_EPISODE_LIMIT TTS_VOICE REWRITE_MODEL DIGEST_MAX_ITEMS API_SECRET_NAME \
    STEP_SA WORKFLOW_SA ENTRY_SA UI_SA UI_API_SA || die "$ENV_ERROR"
  # Only dev has AGENT_SA, the account of the worker sessions.
  if (( AGENTS )); then
    require_vars "$file" AGENT_SA || die "$ENV_ERROR"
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
    [[ -n $AGENT_GOOGLE_ACCOUNT ]] || die "AGENT_GOOGLE_ACCOUNT is empty in config/${ENVIRONMENT}/gcp.env"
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
  if { [[ -n $SEL_STEPS ]] || (( DEPLOY_ENTRY || DEPLOY_UI_API || DEPLOY_UI )); } && (( ! AGENTS )); then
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
  if (( DEPLOY_ENTRY )); then
    progress "Building image linkcast-entry:${COMMIT} (usually 1-2 minutes)..."
    build_image "_IMAGE=${IMAGE_REPO}/linkcast-entry:${COMMIT}" src/linkcast/pipeline/entry/cloudbuild.yaml build-entry.log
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

public_url() {
  # The address users see (#298): the custom domain, the second argument, or the
  # address of Cloud Run when it is empty. Internal calls and checks use service_url.
  if [[ -n $2 ]]; then
    printf 'https://%s' "$2"
  else
    service_url "$1"
  fi
}

check_closed() {
  # A request with no sign-in must not get in: the service and the path to call.
  local url code
  url=$(service_url "$1")
  code=$(curl -s -o /dev/null -m 60 -w '%{http_code}' "${url}$2") || die "could not call $1"
  [[ $code != 2* ]] || die "$1 answers a request with no sign-in"
  say "check ok: $1 refuses a request with no sign-in ($code)"
}

check_wrong_token() {
  # A wrong token gets 401: the entry runs, and reads Firestore (#260). A 503
  # says that it could not check the token; a 404, that the service is closed.
  local url code
  url=$(service_url "$1")
  code=$(curl -s -o /dev/null -m 60 -w '%{http_code}' -X POST -H "Authorization: Bearer wrong-token" \
    -H "Content-Type: application/json" -d '{}' "${url}/links") || die "could not call $1"
  [[ $code == "401" ]] || die "$1 answers a wrong token with $code, not 401"
  say "check ok: $1 refuses a wrong token (401)"
}

iap_audience() {
  # The audience of the identity that IAP signs for the frontend (#262). The
  # project number is the namespace of the entry service; it is never printed.
  local number
  number=$(gcloud run services describe "linkcast-entry-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(metadata.namespace)' 2>/dev/null) || die "could not read the project number"
  [[ $number =~ ^[0-9]+$ ]] || die "the project number has an invalid form"
  printf '/projects/%s/locations/%s/services/linkcast-ui-%s' "$number" "$REGION" "$ENVIRONMENT"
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

grant_invoker() {
  # For prod only (#288), maintainer's mode: who may call one service. Terraform
  # leaves these grants to the services. Safe to repeat; nothing else is granted.
  local service=$1 account=$2 who=$3
  [[ $ENVIRONMENT == "prod" ]] && (( ! AGENTS )) || return 0
  gcloud run services add-iam-policy-binding "$service" --region "$REGION" --project "$PROJECT_ID" \
    --member="serviceAccount:${account}" --role=roles/run.invoker --quiet </dev/null >/dev/null 2>"$LOGDIR/grant-${service}.log" \
    || die "could not let $who call $service; wait a few minutes and run the same command again (the error of gcloud is in $LOGDIR/grant-${service}.log)"
  say "check ok: $who may call $service"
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

check_no_base_image() {
  # #341: a service with automatic base image updates can get a new operating
  # system layer without a deploy. Read back both settings, and die if one is set.
  local name=$1 value
  value=$(gcloud run services describe "$name" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(spec.template.spec.runtimeClassName)' 2>/dev/null) \
    || die "could not read the runtime class of $name"
  [[ -z $value ]] || die "$name still has automatic base image updates (runtime class)"
  value=$(gcloud run services describe "$name" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(spec.template.metadata.annotations."run.googleapis.com/base-images")' 2>/dev/null) \
    || die "could not read the base image of $name"
  [[ -z $value ]] || die "$name still has an automatic base image"
}

step_deploy() {
  STEP="deploy"
  local step url concurrency
  # The invoker policy is the maintainer's: agents' mode sets none, so it
  # updates only services that exist, except ui-api and ui, whose first deploy
  # creates them, private.
  local entry_invoker_args=("--allow-unauthenticated")
  INVOKER_ARGS=()
  if (( AGENTS )); then
    entry_invoker_args=()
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
    grant_invoker "linkcast-step-${step}-${ENVIRONMENT}" "${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com" "$WORKFLOW_SA"
    progress_done
  done

  if (( DEPLOY_WORKFLOW )); then
    progress "Deploying the workflow linkcast-episode-${ENVIRONMENT} (usually under 1 minute)..."
    fill_missing_urls
    say "log: $LOGDIR/deploy-workflow.log"
    # The label says which commit runs: the workflow has no image to read it from (#327).
    gcloud workflows deploy "linkcast-episode-${ENVIRONMENT}" \
      --source="$SRC/src/linkcast/pipeline/workflow.yaml" \
      --location="$REGION" --project "$PROJECT_ID" \
      --service-account="${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      --labels="commit=${COMMIT}" \
      --set-env-vars="ENVIRONMENT=${ENVIRONMENT},PIPELINE_BUCKET=${PIPELINE_BUCKET},STEP_MAX_RETRIES=${STEP_MAX_RETRIES},STEP_TIMEOUT_SECONDS=${STEP_TIMEOUT_SECONDS},STEP_RETRY_WAIT_SECONDS=${STEP_RETRY_WAIT_SECONDS},STEP_URL_EXTRACTION=${STEP_URL_EXTRACTION},STEP_URL_REWRITE=${STEP_URL_REWRITE},STEP_URL_AUDIO=${STEP_URL_AUDIO},STEP_URL_MP3=${STEP_URL_MP3},STEP_URL_FEED=${STEP_URL_FEED}" \
      </dev/null >"$LOGDIR/deploy-workflow.log" 2>&1 || die "the deploy of the workflow failed"
    progress_done
  fi

  if (( DEPLOY_ENTRY )); then
    progress "Deploying the entry function linkcast-entry-${ENVIRONMENT} (usually 1-2 minutes)..."
    say "log: $LOGDIR/deploy-entry.log"
    # The entry has an image of ours, with no automatic base image updates (#341).
    # One request at a time, on one instance, so the daily counter of #14 serves
    # a flood of calls, rejected ones included, one after the other.
    # It is public: the function itself checks the token, by its hash in the
    # Firestore collection users (#260), or the identity of the backend of the
    # web page (#262). It receives no secret, and the one of an earlier revision
    # is removed.
    gcloud run deploy "linkcast-entry-${ENVIRONMENT}" \
      --image="${IMAGE_REPO}/linkcast-entry:${COMMIT}" --clear-base-image \
      --region="$REGION" --project "$PROJECT_ID" \
      --service-account="${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      ${entry_invoker_args[@]+"${entry_invoker_args[@]}"} \
      --clear-secrets --labels="commit=${COMMIT}" \
      --set-env-vars="WORKFLOW=projects/${PROJECT_ID}/locations/${REGION}/workflows/linkcast-episode-${ENVIRONMENT},ENVIRONMENT=${ENVIRONMENT},DAILY_EPISODE_LIMIT=${DAILY_EPISODE_LIMIT},DIGEST_MAX_ITEMS=${DIGEST_MAX_ITEMS},BACKEND_ACCOUNT=${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      --min-instances=0 --max-instances=1 --max=1 --concurrency=1 \
      </dev/null >"$LOGDIR/deploy-entry.log" 2>&1 || die "the deploy of the entry function failed"
    check_no_base_image "linkcast-entry-${ENVIRONMENT}"
    check_live_maxima "linkcast-entry-${ENVIRONMENT}" 1
    check_wrong_token "linkcast-entry-${ENVIRONMENT}"
    progress_done
  fi

  # The backend goes first: the frontend reads its address.
  if (( DEPLOY_UI_API )); then
    local entry_url audience page_url
    entry_url=$(service_url "linkcast-entry-${ENVIRONMENT}")
    audience=$(iap_audience)
    # The welcome episode links to the page (#267). At the very first deploy there
    # is none yet, and the list is empty: no link until the backend is deployed again.
    page_url=$(gcloud run services list --region "$REGION" --project "$PROJECT_ID" \
      --filter="metadata.name=linkcast-ui-${ENVIRONMENT}" --format='value(status.url)' 2>/dev/null) \
      || die "could not read the address of linkcast-ui-${ENVIRONMENT}"
    [[ -z $page_url || -z $UI_DOMAIN ]] || page_url="https://${UI_DOMAIN}"
    # It receives no secret, and the one of an earlier revision is removed (#262).
    deploy_ui_service ui-api "$UI_API_SA" /links \
      --clear-secrets \
      --set-env-vars="^@^ENVIRONMENT=${ENVIRONMENT}@PIPELINE_BUCKET=${PIPELINE_BUCKET}@FEED_BUCKET=${FEED_BUCKET}@ENTRY_URL=${entry_url}@IAP_AUDIENCE=${audience}@PAGE_URL=${page_url}@DAILY_EPISODE_LIMIT=${DAILY_EPISODE_LIMIT}@GOOGLE_CLOUD_PROJECT=${PROJECT_ID}"
    grant_invoker "linkcast-ui-api-${ENVIRONMENT}" "${UI_SA}@${PROJECT_ID}.iam.gserviceaccount.com" "$UI_SA"
  fi
  if (( DEPLOY_UI )); then
    local api_url feed_url entry_url description
    api_url=$(service_url "linkcast-ui-api-${ENVIRONMENT}")
    # The addresses that "Connections" shows.
    feed_url=$(public_url "linkcast-feed-${ENVIRONMENT}" "$FEED_DOMAIN")
    entry_url=$(public_url "linkcast-entry-${ENVIRONMENT}" "$ENTRY_DOMAIN")
    deploy_ui_service ui "$UI_SA" / \
      --set-env-vars="^@^ENVIRONMENT=${ENVIRONMENT}@API_URL=${api_url}@FEED_URL=${feed_url}@ENTRY_URL=${entry_url}"
    description=$(gcloud run services describe "linkcast-ui-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" 2>/dev/null) \
      || die "could not read the frontend"
    local runbook="infra/ui.md"
    [[ $ENVIRONMENT != "prod" ]] || runbook="infra/prod-deploy.md"
    if [[ $description == *"Iap Enabled: true"* ]]; then
      say "IAP is on for the frontend"
      # IAP's own account calls the page; it exists once IAP has been turned on.
      grant_invoker "linkcast-ui-${ENVIRONMENT}" "service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com" "IAP"
    else
      say "IAP is off for the frontend: see $runbook"
    fi
    if [[ $ENVIRONMENT == "prod" ]]; then
      # The backend reads the address of the page at its deploy, for the link of
      # the welcome episode; before the page existed it had none.
      local page_url
      page_url=$(public_url "linkcast-ui-${ENVIRONMENT}" "$UI_DOMAIN")
      gcloud run services update "linkcast-ui-api-${ENVIRONMENT}" --region "$REGION" --project "$PROJECT_ID" \
        --update-env-vars="PAGE_URL=${page_url}" </dev/null >"$LOGDIR/page-url.log" 2>&1 \
        || die "could not give the backend the address of the page"
      say "check ok: the backend has the address of the page"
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
  read_config
  step_confirm
  read_setup
  step_account
  step_build
  step_deploy
  step_checks
  step_result
}

main "$@"
