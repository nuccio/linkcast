#!/usr/bin/env bash
# Updates the running LinkCast feed service: builds the image of the latest main
# with Cloud Build, deploys it, runs the checks of step 11 of infra/setup.md and
# cleans up. Run by the maintainer, from their own terminal, for dev or prod; a
# worker session runs it for dev only, in agents' mode (set when AGENT_ROLE is
# set); see "Updating the service" in infra/setup.md and "GCP access of the
# sessions" in docs/maintainer-agent-workflow.md.
# Usage: ./gcp-deploy.sh dev|prod
#
# Agents' mode: dev only; it refuses unless gcloud impersonates AGENT_SA and holds only the agents' Google
# account; it asks
# for no typed confirmation; it needs a clean checkout at origin/main (after a
# fetch, no switch and no pull); it never enables, disables or lists APIs; the
# build runs as AGENT_SA with its source and logs under dev/build/ of the
# pipeline bucket; it never reads the feed service token, so the checks with it
# are skipped.
#
# The script never logs in or out. It prints step names, statuses, exit codes,
# API names, the image tag (the commit) and the revision name, and nothing else.
set -euo pipefail
umask 077

# Everything is in functions, and main is called on the last line, so bash has
# read the whole file before it runs any of it (the pull below may replace it).

# A value inherited from the caller's environment must never become exported.
unset FEED_TOKEN SERVICE_URL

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
BUCKET_NAME=""
PIPELINE_BUCKET=""
AGENT_SA=""
AGENT_GOOGLE_ACCOUNT=""
FEED_SA=""
FEED_TOKEN_SECRET=""
P_NAME=""
P_VALUE=""
ENVIRONMENT=""
SERVICE=""
FEED_TITLE=""
USAGE="usage: ./gcp-deploy.sh dev|prod"
IMAGE_REPO=""
COMMIT=""
SERVICE_URL=""
FEED_TOKEN=""
CHECK_FAILED=0

say() { printf '%s\n' "$*"; }
die() { printf 'deploy: %s\n' "$*" >&2; exit 1; }

# Progress lines: a counter, the local time and what is about to run; the
# command output that goes to a log file never reaches the terminal.
PROGRESS_N=0
PROGRESS_TOTAL=7 # set again by step_terminal in agents' mode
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
    progress "Cleaning up: deleting the Cloud Build buckets (usually under 1 minute)..."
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
      printf 'FAILED at step: cleanup; finish it by hand with the steps of "Updating the service" in infra/setup.md\n' >&2
    fi
  fi
  if (( rc == 0 )); then
    say "Total time: ${SECONDS}s"
  fi
  if [[ -n $WORK && -d $WORK ]]; then
    if (( rc == 0 )); then
      rm -rf "${WORK:?}"
    else
      printf 'Logs kept in %s (they may hold the project id and the service address: read them, then delete the folder)\n' "$WORK" >&2
    fi
  fi
  exit "$rc"
}

step_terminal() {
  STEP="terminal"
  if [[ -n ${AGENT_ROLE:-} ]]; then
    AGENTS=1
    PROGRESS_TOTAL=5
  elif [[ -n ${CLAUDECODE:-} || -n ${AGENT_GH_LOGIN:-} ]]; then
    die "refusing to run inside a Claude Code shell or a session preset"
  fi
  if (( ! AGENTS )); then
    if ! { : </dev/tty; } 2>/dev/null || [[ ! -t 0 || ! -t 1 ]]; then
      die "refusing to run without a terminal"
    fi
  fi
  local tool
  for tool in git curl gcloud; do
    type -P "$tool" >/dev/null 2>&1 || die "missing tool: $tool"
  done
  [[ ${1:-} == "dev" || ${1:-} == "prod" ]] || die "$USAGE"
  if (( AGENTS )); then
    [[ $1 == "dev" ]] || die "agents' mode deploys dev only"
  fi
}

step_confirm() {
  # Asked in the copy that actually runs, after the pull and the re-exec; the
  # marker of the pull never skips it. Agents' mode asks nothing: the session's
  # own decision is the confirmation.
  STEP="confirm"
  say "This run will: read gcp.env and config/${ENVIRONMENT}.env as data, build the image of this commit"
  if (( AGENTS )); then
    say "with Cloud Build as the agents' account, deploy the service ${SERVICE} with --max-instances=1 --max=1,"
    say "then run the checks that need no feed token. It never logs in or out of gcloud."
    return 0
  fi
  say "with Cloud Build, deploy the service ${SERVICE} with --max-instances=1 --max=1, run the checks,"
  say "then delete the Cloud Build buckets. It never logs in or out of gcloud."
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
  if [[ -n ${GCP_DEPLOY_PULLED_AT:-} ]]; then
    [[ $(git rev-parse HEAD) == "$GCP_DEPLOY_PULLED_AT" ]] || die "HEAD moved after the pull"
    [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "HEAD is not origin/main"
    return 0
  fi
  git switch main
  git pull --ff-only
  [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "local main is not the same commit as origin/main"
  GCP_DEPLOY_PULLED_AT=$(git rev-parse HEAD)
  export GCP_DEPLOY_PULLED_AT
  exec bash "$root/gcp-deploy.sh" "$@"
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

read_config() {
  # Reads config/<environment>.env as data: the channel title, the name of the
  # feed service account and the name of the feed token secret. The title goes
  # into a comma-separated list of variables, so only these characters pass.
  # Other valid NAME=value lines are not used here: pipeline-deploy.sh checks them.
  STEP="config"
  local file="config/$1.env" line
  ENVIRONMENT=$1
  SERVICE="linkcast-feed-${ENVIRONMENT}"
  [[ -f $file ]] || die "$file not found"
  while IFS= read -r line || [[ -n $line ]]; do
    parse_assignment "$line" || continue
    case $P_NAME in
      FEED_TITLE) [[ $P_VALUE =~ ^[A-Za-z0-9\ ()_-]+$ ]] && FEED_TITLE=$P_VALUE ;;
      FEED_SA) [[ $P_VALUE =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]] && FEED_SA=$P_VALUE ;;
      FEED_TOKEN_SECRET) [[ $P_VALUE =~ ^[a-z][a-z0-9-]{4,98}[a-z0-9]$ ]] && FEED_TOKEN_SECRET=$P_VALUE ;;
      # Only dev has it: the account of the worker sessions, for agents' mode.
      AGENT_SA) [[ $P_VALUE =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]] && AGENT_SA=$P_VALUE ;;
    esac
  done <"$file"
  [[ -n $FEED_TITLE ]] || die "FEED_TITLE is missing or has an invalid form in $file"
  [[ -n $FEED_SA ]] || die "FEED_SA is missing or has an invalid form in $file (lower-case letters, digits and hyphens)"
  [[ -n $FEED_TOKEN_SECRET ]] || die "FEED_TOKEN_SECRET is missing or has an invalid form in $file (lower-case letters, digits and hyphens)"
  if (( AGENTS )); then
    [[ -n $AGENT_SA ]] || die "AGENT_SA is missing or has an invalid form in $file (lower-case letters, digits and hyphens)"
  fi
}

read_setup() {
  # Reads gcp.env as data: NAME=value lines of known names, never sourced or executed.
  # This script uses three of them (four in agents' mode) and only checks that the others are known names.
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
      BUCKET_NAME) [[ $value =~ ^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$ ]] || die "BUCKET_NAME in $file has an invalid form"; BUCKET_NAME=$value ;;
      PIPELINE_BUCKET) [[ $value =~ ^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$ ]] || die "PIPELINE_BUCKET in $file has an invalid form"; PIPELINE_BUCKET=$value ;;
      # Values of the removed digest reader (#252): an old gcp.env may still hold them.
      DIGEST_PARENT_PAGE_ID | DIGEST_TITLE_PREFIX) ;;
      # The test user of `linkcast-ctl verify` (#278): not used here.
      TEST_USER) ;;
      # Agents' mode compares it with the active gcloud account; it is never printed.
      AGENT_GOOGLE_ACCOUNT) AGENT_GOOGLE_ACCOUNT=$value ;;
      *) die "line $number of $file sets $P_NAME, which is not a variable of gcp.example.env" ;;
    esac
  done <"$file"
  [[ -n $PROJECT_ID ]] || die "PROJECT_ID is missing or empty in $file"
  [[ -n $REGION ]] || die "REGION is missing or empty in $file"
  [[ -n $BUCKET_NAME ]] || die "BUCKET_NAME is missing or empty in $file"
  if (( AGENTS )); then
    [[ -n $PIPELINE_BUCKET ]] || die "PIPELINE_BUCKET is missing or empty in $file"
  fi
  IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast"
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
  WORK=$(mktemp -d "${TMPDIR:-/tmp}/gcp-deploy.XXXXXX")
  LOGDIR="$WORK/logs"
  SRC="$WORK/src"
  mkdir -p "$LOGDIR" "$SRC"
}

step_build() {
  STEP="build"
  CHANGING=1
  # Agents' mode never touches the APIs: Cloud Build stays enabled (setup step 3 of
  # infra/agents-access.md). The build runs as the agents' account, with its
  # source and logs under dev/build/ of the pipeline bucket.
  local build_args=()
  if (( AGENTS )); then
    build_args=(
      --service-account "projects/${PROJECT_ID}/serviceAccounts/${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"
      --gcs-source-staging-dir "gs://${PIPELINE_BUCKET}/dev/build/source"
      --gcs-log-dir "gs://${PIPELINE_BUCKET}/dev/build/logs"
    )
  else
    progress "Enabling the Cloud Build API (usually under 1 minute)..."
    gcloud services enable cloudbuild.googleapis.com --project "$PROJECT_ID" >/dev/null 2>&1 \
      || die "could not enable the Cloud Build API"
    progress_done
  fi
  COMMIT=$(git rev-parse --short=12 HEAD)
  ( umask 022; git archive HEAD | tar -x -C "$SRC" )
  local attempts=0
  progress "Building image linkcast:${COMMIT} (usually 1-2 minutes)..."
  say "log: $LOGDIR/build.log"
  while true; do
    if gcloud builds submit "$SRC" --tag "${IMAGE_REPO}:${COMMIT}" \
      --region "$REGION" --project "$PROJECT_ID" ${build_args[@]+"${build_args[@]}"} >"$LOGDIR/build.log" 2>&1; then
      break
    fi
    if grep -q 'PERMISSION_DENIED' "$LOGDIR/build.log" && (( attempts < 3 )); then
      attempts=$((attempts + 1))
      say "build: PERMISSION_DENIED right after enabling the API; retry $attempts of 3 in 60 seconds"
      sleep 60
    else
      die "the build failed"
    fi
  done
  progress_done
}

step_deploy() {
  STEP="deploy"
  progress "Deploying the service ${SERVICE} (usually 1-2 minutes)..."
  say "log: $LOGDIR/deploy.log"
  gcloud run deploy "$SERVICE" \
    --image="${IMAGE_REPO}:${COMMIT}" \
    --region="$REGION" --project "$PROJECT_ID" \
    --service-account="${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
    --update-env-vars="AUDIO_BUCKET=${BUCKET_NAME},AUDIO_PREFIX=${ENVIRONMENT}/,FEED_TITLE=${FEED_TITLE}" \
    --clear-secrets \
    --min-instances=0 --max-instances=1 --max=1 \
    --memory=512Mi --cpu=1 --cpu-throttling \
    </dev/null >"$LOGDIR/deploy.log" 2>&1 || die "the deploy failed"
  progress_done
  local max service_max
  progress "Reading the live maxima of instances (a few seconds)..."
  max=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(spec.template.metadata.annotations."autoscaling.knative.dev/maxScale")' 2>/dev/null) \
    || die "could not read the live maximum of instances"
  [[ $max == "1" ]] || die "the live maximum of instances is not 1"
  # The service-level maximum (#174): without it Cloud Run's default of 20 would
  # apply as soon as several revisions served traffic.
  service_max=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(metadata.annotations."run.googleapis.com/maxScale")' 2>/dev/null) \
    || die "could not read the live service maximum of instances"
  [[ $service_max == "1" ]] || die "the live service maximum of instances is not 1"
  progress_done
}

check_status() {
  # name, expected, format, path, extra curl config line. The address and the
  # token reach curl on its standard input, never in its arguments.
  local name=$1 want=$2 fmt=$3 path=$4 extra=${5-} got
  got=$(printf 'url = "%s%s"\n%s\n' "$SERVICE_URL" "$path" "$extra" | curl -s -o /dev/null -w "$fmt" --max-time 60 --config -) || got="curl-error"
  if [[ $got == "$want" ]]; then
    say "check ok: $name"
  else
    say "check FAILED: $name (got $got, expected $want)"
    CHECK_FAILED=1
  fi
}

step_checks() {
  STEP="checks"
  local cover env_text
  progress "Running the checks (about 30 seconds)..."
  SERVICE_URL=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(status.url)' 2>/dev/null) || die "could not read the service address"
  if (( AGENTS )); then
    [[ -n $SERVICE_URL ]] || die "the service address is empty"
  else
    FEED_TOKEN=$(gcloud secrets versions access latest --secret="$FEED_TOKEN_SECRET" --project "$PROJECT_ID" 2>/dev/null) \
      || die "could not read the feed token"
    [[ -n $SERVICE_URL && -n $FEED_TOKEN ]] || die "the service address or the feed token is empty"
  fi
  env_text=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(spec.template.spec.containers[0].env)' 2>/dev/null) || die "could not read the live environment"
  cover=$(grep -o "'name': 'COVER_FILE', 'value': '[^']*'" <<<"$env_text" | sed "s/.*'value': '//; s/'\$//" || true)
  cover=${cover:-linkcast-cover-v1.png}
  [[ $cover =~ ^[A-Za-z0-9._-]+\.png$ ]] || die "the live COVER_FILE has an invalid form"

  local plain='%{http_code}'
  if (( ! AGENTS )); then
    check_status "feed with the right token" 200 "$plain" "/feed/$FEED_TOKEN/feed.xml"
    check_status "mp3 with a byte range" 206 "$plain" "/feed/$FEED_TOKEN/episodes/test-episode.mp3" 'header = "Range: bytes=0-1023"'
  fi
  check_status "wrong token, feed" 404 "$plain" "/feed/wrong-token/feed.xml"
  check_status "wrong token, mp3" 404 "$plain" "/feed/wrong-token/episodes/test-episode.mp3"
  check_status "no token, feed" 404 "$plain" "/feed/feed.xml"
  check_status "empty token, feed" 404 "$plain" "/feed//feed.xml"
  check_status "no token, mp3" 404 "$plain" "/episodes/test-episode.mp3"
  if (( ! AGENTS )); then
    check_status "cover with the right token" "200 image/png" '%{http_code} %{content_type}' "/feed/$FEED_TOKEN/$cover"
  fi
  check_status "cover with a wrong token" 404 "$plain" "/feed/wrong-token/$cover"
  if (( ! AGENTS )); then
    check_status "mp3 through the file route" 404 "$plain" "/feed/$FEED_TOKEN/test-episode.mp3"

    if ( set +o pipefail; printf 'url = "%s%s"\n' "$SERVICE_URL" "/feed/$FEED_TOKEN/feed.xml" \
      | curl -s --max-time 60 --config - | grep -q '<itunes:image' ); then
      say "check ok: the feed has itunes:image"
    else
      say "check FAILED: the feed has no itunes:image"
      CHECK_FAILED=1
    fi
  else
    say "checks with the feed token skipped (agents' mode never reads it)"
  fi

  progress_done
  (( CHECK_FAILED == 0 )) || die "a check failed"
}

step_result() {
  STEP="result"
  local revision
  progress "Reading the deployed revision (a few seconds)..."
  revision=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(status.latestReadyRevisionName)' 2>/dev/null) || revision="unknown"
  progress_done
  say "Deployed revision: $revision"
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
  step_confirm
  read_setup
  step_account
  step_build
  step_deploy
  step_checks
  step_result
}

main "$@"
