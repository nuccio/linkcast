#!/usr/bin/env bash
# Puts the code of one commit into one environment: builds with Cloud Build the
# images that the registry does not have for that commit, updates the image of the
# services and the source of the workflow, runs the checks and cleans up. It sets
# no setting of a service or of the workflow (variables, account, limits, ingress,
# IAP, grants): Terraform owns them (./terraform.sh). Run by the release trigger
# of Cloud Build, in unattended mode (#356); by the maintainer, in a terminal, for
# dev or prod; and by a worker session for dev only, in agents' mode (set when
# AGENT_ROLE is set). See infra/prod-deploy.md, infra/pipeline.md and "GCP access
# of the sessions" in docs/maintainer-agent-workflow.md.
# Usage: ./deploy.sh --env prod [--tag <tag>]
#        ./deploy.sh --env dev [--branch <name> | --tag <tag>] [parts]
#        ./deploy.sh --env dev|prod --unattended [--settings-applied] [--tag <tag>]
# The parts are feed, entry, ui-api, ui, workflow and step:<name>. With no part,
# everything. prod is always complete.
#
# The value of --env alone decides which files are read: config/<env>/app.env and
# config/<env>/gcp.env, as data (scripts/read-env.sh). Values of the shell are
# never used.
#
# --tag goes back to a release: the script of main deploys the code of a prod-
# tag whose commit is on main. If the settings changed after the tag, the
# maintainer confirms that the settings of the tag are applied.
#
# Agents' mode: dev only; it refuses unless gcloud impersonates AGENT_SA and holds
# only the agents' Google account; it asks for no typed confirmation; it needs a
# clean checkout at origin/main (after a fetch, no switch and no pull) or, with
# --branch <name>, at the pushed commit of that branch (check_branch, #327); it
# never enables, disables or lists APIs; builds run as AGENT_SA with their source
# and logs under dev/build/ of the pipeline bucket; it never reads the feed
# service token, so the checks with it are skipped.
#
# Unattended mode (--unattended, only for the release trigger,
# infra/terraform/foundations/release.tf): it refuses a Claude Code shell, needs
# no terminal and asks nothing; it needs a clean checkout at origin/main and the
# gcloud account RELEASE_SA; it is always complete. It builds as RELEASE_SA, with
# source and logs under <env>/build/ of the pipeline bucket, enables no API, reads
# no secret and uploads no file. Before any change it stops if the settings differ
# from those of the deployed commit (--settings-applied goes on). If it fails, it
# prints the end of the last log.
#
# The script never logs in or out. It prints step names, statuses, exit codes,
# API and service names, the branch, the tag, the files of a refusal or of a
# changed setting, the commit and the release link, and nothing else.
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
BUILT=0
CLEANUP_FAILED=0
CANCELLED=0
AGENTS=0
UNATTENDED=0
SETTINGS_APPLIED=0
ENVIRONMENT=""
BRANCH=""
TAG=""
DEPLOY_SHA=""
COMMIT=""
PROJECT_ID=""
PROJECT_NUMBER=""
REGION=""
BUCKET_NAME=""
PIPELINE_BUCKET=""
AGENT_SA=""
AGENT_GOOGLE_ACCOUNT=""
RELEASE_SA=""
FEED_TOKEN_SECRET=""
COVER_FILE=""
IMAGE_REPO=""
SERVICE_URL=""
FEED_TOKEN=""
WITH_TOKEN=0
CHECK_FAILED=0
BUILD_ARGS=()
# Every part, in the order of the deploy; SEL holds the selected ones.
ALL_PARTS="step:extraction step:rewrite step:audio step:mp3 step:feed workflow entry feed ui-api ui"
SEL=""
USAGE="usage: ./deploy.sh --env prod [--tag <tag>] | --env dev [--branch <name> | --tag <tag>] [feed] [entry] [ui-api] [ui] [workflow] [step:extraction|step:rewrite|step:audio|step:mp3|step:feed]... | --env dev|prod --unattended [--settings-applied] [--tag <tag>]"
RELEASES="https://github.com/nuccio/linkcast/releases/new"

say() { printf '%s\n' "$*"; }
die() { printf 'deploy: %s\n' "$*" >&2; exit 1; }

# Agents' mode and unattended mode have narrow rights: builds run as a service
# account under <env>/build/ of the pipeline bucket, no API is enabled, no
# project number or secret is read, no bucket is deleted and no file uploaded.
scoped() {
  (( AGENTS || UNATTENDED ))
}

# Progress lines: a counter, the local time and what is about to run; the
# command output that goes to a log file never reaches the terminal.
PROGRESS_N=0
PROGRESS_TOTAL=1 # set by step_build, once the missing images are known
PROGRESS_START=0
progress() {
  PROGRESS_N=$((PROGRESS_N + 1))
  PROGRESS_START=$SECONDS
  printf '[%d/%d %s] %s\n' "$PROGRESS_N" "$PROGRESS_TOTAL" "$(date '+%H:%M:%S')" "$*"
}
progress_done() { say "done in $((SECONDS - PROGRESS_START))s"; }

selected() {
  case " $SEL " in *" $1 "*) return 0 ;; esac
  return 1
}

service_of() {
  # The Cloud Run service of a part.
  case $1 in
    step:*) printf 'linkcast-step-%s-%s' "${1#step:}" "$ENVIRONMENT" ;;
    *) printf 'linkcast-%s-%s' "$1" "$ENVIRONMENT" ;;
  esac
}

image_of() {
  # The image of a part; one image for every step, none for the workflow.
  case $1 in
    step:*) printf 'linkcast-pipeline' ;;
    feed) printf 'linkcast' ;;
    workflow) ;;
    *) printf 'linkcast-%s' "$1" ;;
  esac
}

cleanup() {
  # Runs once, from the trap, after the first change to the project. In agents'
  # and unattended mode the builds use no bucket of their own: only the local
  # source goes.
  STEP="cleanup"
  if ! scoped && (( BUILT )); then
    PROGRESS_N=$((PROGRESS_TOTAL - 1))
    progress "Cleaning up: deleting the Cloud Build buckets (sources, regional sources, logs) (usually under 1 minute)..."
    # The Cloud Build API stays enabled.
    local bucket buckets="${PROJECT_ID}_cloudbuild ${PROJECT_ID}_${REGION}_cloudbuild"
    # The regional logs bucket is named with the project number.
    if [[ $PROJECT_NUMBER =~ ^[0-9]+$ ]]; then
      buckets="$buckets ${PROJECT_NUMBER}-${REGION}-cloudbuild-logs"
    fi
    for bucket in $buckets; do
      if gcloud storage ls --project "$PROJECT_ID" "gs://${bucket}" >/dev/null 2>&1; then
        gcloud storage rm --recursive --project "$PROJECT_ID" "gs://${bucket}" >/dev/null 2>&1 \
          || { say "cleanup: could not delete a Cloud Build bucket"; CLEANUP_FAILED=1; }
      fi
    done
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
      printf 'FAILED at step: cleanup; delete the Cloud Build buckets by hand (infra/setup.md)\n' >&2
    fi
  fi
  if (( rc == 0 )); then
    say "Total time: ${SECONDS}s"
  fi
  if [[ -n $WORK && -d $WORK ]]; then
    if (( rc == 0 )); then
      rm -rf "${WORK:?}"
    elif (( UNATTENDED )); then
      show_last_log
    else
      printf 'Logs kept in %s (they may hold the project id and the service addresses: read them, then delete the folder)\n' "$WORK" >&2
    fi
  fi
  exit "$rc"
}

show_last_log() {
  # The machine of the build disappears with its logs: the end of the newest one
  # goes to the build log. No token is read in this mode, so no log holds one.
  local newest
  newest=$(ls -t "$LOGDIR" 2>/dev/null | head -n 1)
  [[ -n $newest && -s $LOGDIR/$newest ]] || return 0
  printf 'Last lines of %s:\n' "$newest" >&2
  tail -n 40 "$LOGDIR/$newest" >&2
}

step_terminal() {
  STEP="terminal"
  # The arguments are not parsed yet: unattended mode is the third one.
  if [[ ${3:-} == "--unattended" ]]; then
    [[ -z ${AGENT_ROLE:-}${CLAUDECODE:-}${AGENT_GH_LOGIN:-} ]] \
      || die "refusing to run inside a Claude Code shell or a session preset"
    UNATTENDED=1
  elif [[ -n ${AGENT_ROLE:-} ]]; then
    AGENTS=1
  elif [[ -n ${CLAUDECODE:-} || -n ${AGENT_GH_LOGIN:-} ]]; then
    die "refusing to run inside a Claude Code shell or a session preset"
  fi
  if ! scoped; then
    if ! { : </dev/tty; } 2>/dev/null || [[ ! -t 0 || ! -t 1 ]]; then
      die "refusing to run without a terminal"
    fi
  fi
  local tool
  for tool in git curl gcloud; do
    type -P "$tool" >/dev/null 2>&1 || die "missing tool: $tool"
  done
  parse_args "$@"
}

parse_args() {
  # --env first, then --unattended and --settings-applied, then --branch or --tag,
  # then the parts (dev only).
  [[ $# -ge 2 && $1 == "--env" && ( $2 == "dev" || $2 == "prod" ) ]] || die "$USAGE"
  ENVIRONMENT=$2
  shift 2
  if (( AGENTS )); then
    [[ $ENVIRONMENT == "dev" ]] || die "agents' mode deploys dev only"
  fi
  if [[ ${1:-} == "--unattended" ]]; then
    UNATTENDED=1
    shift
    if [[ ${1:-} == "--settings-applied" ]]; then
      SETTINGS_APPLIED=1
      shift
    fi
  fi
  case ${1:-} in
    --branch)
      (( AGENTS )) || die "--branch is for a worker session, for dev only"
      # No leading "-", so a name is never an option of git.
      [[ ${2:-} =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || die "$USAGE"
      BRANCH=$2
      shift 2
      ;;
    --tag)
      [[ ${2:-} =~ ^prod-[0-9]{4}-[0-9]{2}-[0-9]{2}(-[0-9]+)?$ ]] || die "--tag takes a tag such as prod-YYYY-MM-DD"
      TAG=$2
      shift 2
      ;;
  esac
  if (( UNATTENDED )); then
    [[ -z $BRANCH && $# -eq 0 ]] || die "unattended mode is always complete: give no branch and no part"
  fi
  parse_parts "$@"
}

parse_parts() {
  # Checks the parts before anything else runs, and puts them in the order of the deploy.
  local part named=""
  [[ $ENVIRONMENT != "prod" || $# -eq 0 ]] || die "prod is always deployed complete: give no part"
  for part in "$@"; do
    [[ $part =~ ^[a-z0-9:-]+$ ]] || die "$USAGE"
    case " $ALL_PARTS " in *" $part "*) ;; *) die "$USAGE" ;; esac
    named="$named $part"
  done
  SEL=""
  for part in $ALL_PARTS; do
    if (( $# > 0 )); then
      case " $named " in *" $part "*) ;; *) continue ;; esac
    fi
    SEL="${SEL:+$SEL }$part"
  done
}

ask() {
  # Waits for the typed word; Enter, or the end of the input (Ctrl+D), cancels.
  local word=$1 answer
  while true; do
    printf 'Type %s to continue, or press Enter to cancel: ' "$word"
    read -r answer </dev/tty || { answer=""; say ""; }
    [[ $answer == "$word" ]] && return 0
    if [[ -z $answer ]]; then
      CANCELLED=1
      say "Cancelled: nothing has changed."
      exit 1
    fi
    say "That is not $word: nothing has changed."
  done
}

check_branch() {
  # --branch (#327): HEAD is the pushed commit of the branch, read from origin now,
  # it holds the latest main, and it changes none of the files that are deployed
  # or applied only after the merge. The script that runs is the branch's own copy:
  # these checks catch mistakes, they are not a guard.
  local ref="refs/heads/$BRANCH" pushed files
  pushed=$(git ls-remote origin "$ref") || die "could not fetch origin"
  [[ -n $pushed ]] || die "branch $BRANCH is not on origin"
  [[ $pushed == "$(git rev-parse HEAD)"$'\t'"$ref" ]] || die "HEAD is not the pushed commit of $BRANCH"
  git merge-base --is-ancestor origin/main HEAD || die "$BRANCH does not hold the latest origin/main"
  files=$(git diff --name-only --no-renames origin/main HEAD -- deploy.sh scripts/read-env.sh \
    src/linkcast/pipeline/step_runs.schema.json config/dev/app.env infra/terraform/services \
    infra/terraform/services-dev) || die "could not compare $BRANCH with origin/main"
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
  if scoped; then
    # No switch and no pull (they fail in a worktree, and the release build has
    # just cloned main): only reviewed code runs with the runtime accounts.
    git fetch origin || die "could not fetch origin"
    if [[ -n $BRANCH ]]; then
      check_branch
    else
      [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "HEAD is not origin/main"
    fi
    return 0
  fi
  if [[ -n ${DEPLOY_PULLED_AT:-} ]]; then
    [[ $(git rev-parse HEAD) == "$DEPLOY_PULLED_AT" ]] || die "HEAD moved after the pull"
    [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "HEAD is not origin/main"
    return 0
  fi
  git switch main
  git pull --ff-only
  [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "local main is not the same commit as origin/main"
  DEPLOY_PULLED_AT=$(git rev-parse HEAD)
  export DEPLOY_PULLED_AT
  exec bash "$root/deploy.sh" "$@"
}

read_config() {
  # Reads config/<environment>/app.env as data. The reader comes from the
  # checkout that step_checkout verified.
  STEP="config"
  local file="config/${ENVIRONMENT}/app.env"
  source scripts/read-env.sh
  read_app_env "$PWD" "$ENVIRONMENT" || die "$ENV_ERROR"
  if selected feed; then
    require_vars "$file" FEED_TOKEN_SECRET || die "$ENV_ERROR"
  fi
  # Only dev has AGENT_SA, the account of the worker sessions.
  if (( AGENTS )); then
    require_vars "$file" AGENT_SA || die "$ENV_ERROR"
  fi
  if (( UNATTENDED )); then
    require_vars "$file" RELEASE_SA || die "$ENV_ERROR"
  fi
}

step_commit() {
  # What is deployed: HEAD, or the commit of the tag, read from origin now (a
  # local tag is never trusted).
  STEP="commit"
  DEPLOY_SHA=$(git rev-parse HEAD)
  if [[ -n $TAG ]]; then
    git fetch --no-tags origin "refs/tags/$TAG" || die "could not fetch the tag $TAG from origin"
    DEPLOY_SHA=$(git rev-parse --verify 'FETCH_HEAD^{commit}') || die "$TAG does not name a commit"
    git merge-base --is-ancestor "$DEPLOY_SHA" origin/main || die "the commit of $TAG is not on main"
  fi
  COMMIT=$(git rev-parse --short=12 "$DEPLOY_SHA")
  # Unattended mode compares the settings with the deployed commit (step_settings).
  if [[ -n $TAG ]] && (( ! UNATTENDED )); then
    check_settings
  fi
}

changed_settings() {
  # The files of the settings that differ between two commits, one for each line.
  git diff --name-only --no-renames "$1" "$2" -- "config/${ENVIRONMENT}/app.env" \
    infra/terraform/services "infra/terraform/services-${ENVIRONMENT}"
}

check_settings() {
  # The settings are not deployed by this script: after a tag, they may differ.
  local files
  files=$(changed_settings "$DEPLOY_SHA" HEAD) || die "could not compare $TAG with HEAD"
  [[ -n $files ]] || return 0
  say "The settings changed after $TAG, in these files:"
  say "$files"
  say "Apply the settings of the tag first, with ./terraform.sh --env $ENVIRONMENT services apply from the tag."
  say "You may leave them as they are if these changes do not matter to the code of the tag."
  if (( ! AGENTS )); then
    ask applied
  fi
}

step_confirm() {
  # Asked in the copy that actually runs, after the pull and the re-exec; the
  # marker of the pull never skips it. Agents' mode asks nothing: the session's
  # own decision is the confirmation.
  STEP="confirm"
  say "This run will: read config/${ENVIRONMENT}/gcp.env and config/${ENVIRONMENT}/app.env as data, then put the"
  say "code of commit ${COMMIT}${TAG:+ (tag $TAG)} into the $ENVIRONMENT environment: $SEL"
  say "It builds the images that the registry does not have with Cloud Build, updates the image of each"
  say "service and the source of the workflow, changes no setting, and runs the checks."
  if (( AGENTS )); then
    say "It runs as the agents' account, and it never logs in or out of gcloud."
    return 0
  fi
  if (( UNATTENDED )); then
    say "It runs unattended, as the release account of the build: it asks nothing, reads no secret and uploads no file."
    return 0
  fi
  if selected feed; then
    say "It uploads the cover and the test episode if they are missing."
  fi
  say "After a build it deletes the Cloud Build buckets, the logs bucket included."
  say "It never logs in or out of gcloud."
  ask deploy
}

read_setup() {
  # Reads config/<environment>/gcp.env as data, never sourced or executed.
  STEP="variables"
  local file="config/${ENVIRONMENT}/gcp.env"
  read_gcp_env "$PWD" "$ENVIRONMENT" || die "$ENV_ERROR"
  require_vars "$file" PROJECT_ID REGION BUCKET_NAME || die "$ENV_ERROR"
  if scoped; then
    require_vars "$file" PIPELINE_BUCKET || die "$ENV_ERROR"
  fi
  IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast"
}

step_account() {
  STEP="account"
  local active adc impersonated
  if (( UNATTENDED )); then
    # The account of the build, which gcloud reads from the metadata server.
    active=$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null || true)
    [[ $active == "${RELEASE_SA}@${PROJECT_ID}.iam.gserviceaccount.com" ]] \
      || die "the active gcloud account is not the release account"
  elif (( AGENTS )); then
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
  WORK=$(mktemp -d "${TMPDIR:-/tmp}/deploy.XXXXXX")
  LOGDIR="$WORK/logs"
  SRC="$WORK/src"
  mkdir -p "$LOGDIR" "$SRC"
}

image_exists() {
  # Only "Image not found" means that it must be built: any other error stops.
  local log="$LOGDIR/describe-$1.log"
  if gcloud artifacts docker images describe "${IMAGE_REPO}/$1:${COMMIT}" --project "$PROJECT_ID" \
    </dev/null >"$log" 2>&1; then
    return 0
  fi
  grep -q 'Image not found' "$log" || die "could not ask the registry for the image $1"
  return 1
}

step_settings() {
  # Unattended mode puts code only. The label "commit" of the workflow names the
  # deployed commit: if the settings differ from it, or it is unknown, nothing
  # changes until the maintainer has applied them.
  (( UNATTENDED )) || return 0
  STEP="settings"
  local name="linkcast-episode-${ENVIRONMENT}" label files
  label=$(gcloud workflows describe "$name" --location "$REGION" --project "$PROJECT_ID" \
    --format='value(labels.commit)' 2>"$LOGDIR/settings.log") || die "could not read the workflow $name"
  if [[ $label =~ ^[0-9a-f]{12}$ ]] && git cat-file -e "${label}^{commit}" 2>/dev/null; then
    files=$(changed_settings "$label" "$DEPLOY_SHA") || die "could not compare the settings"
    [[ -n $files ]] || return 0
    say "The settings differ between the deployed commit $label and commit $COMMIT, in these files:"
    say "$files"
  else
    say "The deployed commit is unknown: the settings cannot be compared."
  fi
  if (( SETTINGS_APPLIED )); then
    say "Going on: the settings were said to be applied."
    return 0
  fi
  die "apply the settings with ./terraform.sh --env $ENVIRONMENT services apply (from the tag, when going back), then run again with _SETTINGS=applied"
}

step_build() {
  STEP="build"
  local part image images="" missing="" parts=0 builds=0 number
  for part in $SEL; do
    parts=$((parts + 1))
    image=$(image_of "$part")
    [[ -n $image ]] || continue
    case " $images " in *" $image "*) continue ;; esac
    images="$images $image"
    if image_exists "$image"; then
      say "image $image:$COMMIT is already in the registry"
    else
      missing="$missing $image"
      builds=$((builds + 1))
    fi
  done
  # Counter: one line for each build and each part, the files, the checks and,
  # for a build by the maintainer on the Mac, enabling, the project number and
  # the cleanup.
  PROGRESS_TOTAL=$((builds + parts + 1))
  if ! scoped && selected feed; then
    PROGRESS_TOTAL=$((PROGRESS_TOTAL + 1))
  fi
  if ! scoped && (( builds > 0 )); then
    PROGRESS_TOTAL=$((PROGRESS_TOTAL + 3))
  fi
  ( umask 022; git archive "$DEPLOY_SHA" | tar -x -C "$SRC" )
  (( builds > 0 )) || return 0
  CHANGING=1
  BUILT=1
  # Agents' and unattended mode never touch the APIs: Cloud Build stays enabled
  # (setup step 3 of infra/agents-access.md). Their builds run as their own
  # account, with source and logs under <env>/build/ of the pipeline bucket.
  BUILD_ARGS=()
  if scoped; then
    local account=$AGENT_SA
    (( ! UNATTENDED )) || account=$RELEASE_SA
    BUILD_ARGS=(
      --service-account "projects/${PROJECT_ID}/serviceAccounts/${account}@${PROJECT_ID}.iam.gserviceaccount.com"
      --gcs-source-staging-dir "gs://${PIPELINE_BUCKET}/${ENVIRONMENT}/build/source"
      --gcs-log-dir "gs://${PIPELINE_BUCKET}/${ENVIRONMENT}/build/logs"
    )
  else
    progress "Enabling the Cloud Build API (usually under 1 minute)..."
    gcloud services enable cloudbuild.googleapis.com --project "$PROJECT_ID" >/dev/null 2>&1 \
      || die "could not enable the Cloud Build API"
    progress_done
    progress "Reading the project number (a few seconds)..."
    number=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)' 2>/dev/null) \
      || die "could not read the project number"
    [[ $number =~ ^[0-9]+$ ]] || die "the project number has an invalid form"
    PROJECT_NUMBER=$number
    progress_done
  fi
  for image in $missing; do
    progress "Building image ${image}:${COMMIT} (usually 1-2 minutes)..."
    build_image "$image"
    progress_done
  done
}

build_image() {
  # One build with Cloud Build. The feed has the Dockerfile of the root; the
  # others, the recipe of their folder (one for the two images of the web page).
  local image=$1 ref="${IMAGE_REPO}/$1:${COMMIT}" log="$LOGDIR/build-$1.log" attempts=0 how=()
  case $image in
    linkcast) how=(--tag "$ref") ;;
    linkcast-pipeline) how=(--config "$SRC/src/linkcast/pipeline/cloudbuild.yaml" "--substitutions=_IMAGE=$ref") ;;
    linkcast-entry) how=(--config "$SRC/src/linkcast/pipeline/entry/cloudbuild.yaml" "--substitutions=_IMAGE=$ref") ;;
    linkcast-ui-api) how=(--config "$SRC/src/linkcast/ui/cloudbuild.yaml" "--substitutions=_IMAGE=$ref,_SERVICE=backend") ;;
    linkcast-ui) how=(--config "$SRC/src/linkcast/ui/cloudbuild.yaml" "--substitutions=_IMAGE=$ref,_SERVICE=frontend") ;;
    *) die "unknown image $image" ;;
  esac
  say "log: $log"
  while true; do
    if gcloud builds submit "$SRC" "${how[@]}" \
      --region "$REGION" --project "$PROJECT_ID" ${BUILD_ARGS[@]+"${BUILD_ARGS[@]}"} >"$log" 2>&1; then
      break
    fi
    if grep -q 'PERMISSION_DENIED' "$log" && (( attempts < 3 )); then
      attempts=$((attempts + 1))
      say "build: PERMISSION_DENIED right after enabling the API; retry $attempts of 3 in 60 seconds"
      sleep 60
    else
      die "the build of $image failed"
    fi
  done
}

step_deploy() {
  # Only the image of a service and the source of the workflow, with its label
  # "commit": nothing else is named, so the settings stay as Terraform set them.
  STEP="deploy"
  CHANGING=1
  local part name log
  for part in $SEL; do
    if [[ $part == "workflow" ]]; then
      name="linkcast-episode-${ENVIRONMENT}"
      log="$LOGDIR/deploy-workflow.log"
      progress "Deploying the workflow $name (usually under 1 minute)..."
      say "log: $log"
      # "deploy" would create a missing workflow, with the wrong account.
      gcloud workflows describe "$name" --location "$REGION" --project "$PROJECT_ID" \
        --format='value(state)' </dev/null >"$log" 2>&1 || die "could not read the workflow $name; Terraform creates it"
      gcloud workflows deploy "$name" \
        --source="$SRC/src/linkcast/pipeline/workflow.yaml" \
        --location="$REGION" --project "$PROJECT_ID" \
        --labels="commit=${COMMIT}" \
        </dev/null >"$log" 2>&1 || die "the deploy of the workflow failed"
    else
      name=$(service_of "$part")
      log="$LOGDIR/deploy-$name.log"
      progress "Deploying the service $name (usually 1-2 minutes)..."
      say "log: $log"
      gcloud run services update "$name" \
        --image="${IMAGE_REPO}/$(image_of "$part"):${COMMIT}" \
        --region="$REGION" --project "$PROJECT_ID" \
        </dev/null >"$log" 2>&1 || die "the deploy of $name failed (a service that does not exist is created by Terraform)"
    fi
    progress_done
  done
}

step_files() {
  # The cover of the podcast and the MP3 of the checks, in the folder of the
  # environment: uploaded if missing, never overwritten. Only on the Mac, by the
  # maintainer.
  STEP="files"
  if scoped || ! selected feed; then
    return 0
  fi
  progress "Uploading the cover and the test episode if missing (a few seconds)..."
  local source name
  for source in assets/cover-art/linkcast-cover-3000.png:linkcast-cover-v1.png infra/test-episode.mp3:test-episode.mp3; do
    name=${source#*:}
    gcloud storage cp --no-clobber "${source%%:*}" "gs://${BUCKET_NAME}/${ENVIRONMENT}/${name}" --project "$PROJECT_ID" \
      </dev/null >"$LOGDIR/upload.log" 2>&1 || die "could not upload $name"
  done
  progress_done
}

fail() {
  say "check FAILED: $*"
  CHECK_FAILED=1
}

describe() {
  # One value of a service; the other arguments go to gcloud.
  local name=$1
  shift
  gcloud run services describe "$name" --region "$REGION" --project "$PROJECT_ID" "$@" 2>/dev/null
}

check_service() {
  # The service serves the image of the commit: it is the image of the template,
  # the latest revision is ready and it receives all the traffic.
  local name=$1 image=$2 got ready created traffic
  got=$(describe "$name" --format='value(spec.template.spec.containers[0].image)') || got=""
  if [[ $got != "${IMAGE_REPO}/${image}:${COMMIT}" ]]; then
    fail "$name does not have the image of commit $COMMIT"
    return 0
  fi
  ready=$(describe "$name" --format='value(status.latestReadyRevisionName)') || ready=""
  created=$(describe "$name" --format='value(status.latestCreatedRevisionName)') || created=""
  if [[ -z $ready || $ready != "$created" ]]; then
    fail "$name: the latest revision is not ready"
    return 0
  fi
  traffic=$(describe "$name" --flatten='status.traffic[]' \
    --format='value(status.traffic.revisionName,status.traffic.percent)') || traffic=""
  if ! grep -qx "$ready"$'\t'"100" <<<"$traffic"; then
    fail "$name: the traffic is not all on the latest revision; if it is pinned: gcloud run services update-traffic $name --to-latest"
    return 0
  fi
  say "check ok: $name serves the image of the commit"
}

check_workflow() {
  local name="linkcast-episode-${ENVIRONMENT}" state label
  state=$(gcloud workflows describe "$name" --location "$REGION" --project "$PROJECT_ID" \
    --format='value(state)' 2>/dev/null) || state="unknown"
  label=$(gcloud workflows describe "$name" --location "$REGION" --project "$PROJECT_ID" \
    --format='value(labels.commit)' 2>/dev/null) || label=""
  if [[ $state != "ACTIVE" ]]; then
    fail "the workflow is $state"
  elif [[ $label != "$COMMIT" ]]; then
    fail "the workflow does not have the label of commit $COMMIT"
  else
    say "check ok: the workflow is active on the commit"
  fi
}

check_closed() {
  # A request with no sign-in must not get in: the service, the path to call and,
  # optionally, the one code expected (403: Cloud Run refuses before the code, so
  # anything else means that the service is public).
  local url code want=${3:-}
  url=$(describe "$1" --format='value(status.url)') || url=""
  if [[ -z $url ]] || ! code=$(curl -s -o /dev/null -m 60 -w '%{http_code}' "${url}$2"); then
    fail "could not call $1"
  elif [[ -n $want && $code != "$want" ]]; then
    fail "$1 answers a request with no sign-in with $code, not $want"
  elif [[ $code == 2* ]]; then
    fail "$1 answers a request with no sign-in"
  else
    say "check ok: $1 refuses a request with no sign-in ($code)"
  fi
}

check_wrong_token() {
  # A wrong token gets 401: the entry runs, and reads Firestore (#260). A 503
  # says that it could not check the token; a 404, that the service is closed.
  local url code
  url=$(describe "$1" --format='value(status.url)') || url=""
  if [[ -z $url ]] || ! code=$(curl -s -o /dev/null -m 60 -w '%{http_code}' -X POST -H "Authorization: Bearer wrong-token" \
    -H "Content-Type: application/json" -d '{}' "${url}/links"); then
    fail "could not call $1"
  elif [[ $code != "401" ]]; then
    fail "$1 answers a wrong token with $code, not 401"
  else
    say "check ok: $1 refuses a wrong token (401)"
  fi
}

read_feed_token() {
  # The secret has no version until the first user is created (#288): the checks
  # with the token wait for it. A read that fails is an error, not "no version".
  local versions
  versions=$(gcloud secrets versions list "$FEED_TOKEN_SECRET" --project "$PROJECT_ID" \
    --filter='state=ENABLED' --limit=1 --format='value(name)' 2>/dev/null) \
    || die "could not read the versions of the feed token secret"
  if [[ -z $versions ]]; then
    say "checks with the feed token skipped: the secret has no enabled version, so no user exists yet"
    return 0
  fi
  FEED_TOKEN=$(gcloud secrets versions access latest --secret="$FEED_TOKEN_SECRET" --project "$PROJECT_ID" 2>/dev/null) \
    || die "could not read the feed token"
  [[ -n $FEED_TOKEN ]] || die "the feed token is empty"
  WITH_TOKEN=1
}

check_status() {
  # name, expected, format, path, extra curl config line. The address and the
  # token reach curl on its standard input, never in its arguments.
  local name=$1 want=$2 fmt=$3 path=$4 extra=${5-} got
  got=$(printf 'url = "%s%s"\n%s\n' "$SERVICE_URL" "$path" "$extra" | curl -s -o /dev/null -w "$fmt" --max-time 60 --config -) || got="curl-error"
  if [[ $got == "$want" ]]; then
    say "check ok: $name"
  else
    fail "$name (got $got, expected $want)"
  fi
}

check_feed() {
  local cover=${COVER_FILE:-linkcast-cover-v1.png}
  [[ $cover =~ ^[A-Za-z0-9._-]+\.png$ ]] || die "COVER_FILE has an invalid form"
  SERVICE_URL=$(describe "$1" --format='value(status.url)') || SERVICE_URL=""
  if [[ -z $SERVICE_URL ]]; then
    fail "could not read the address of $1"
    return 0
  fi
  if ! scoped; then
    read_feed_token
  fi

  local plain='%{http_code}'
  if (( WITH_TOKEN )); then
    check_status "feed with the right token" 200 "$plain" "/feed/$FEED_TOKEN/feed.xml"
    check_status "mp3 with a byte range" 206 "$plain" "/feed/$FEED_TOKEN/episodes/test-episode.mp3" 'header = "Range: bytes=0-1023"'
  fi
  check_status "wrong token, feed" 404 "$plain" "/feed/wrong-token/feed.xml"
  check_status "wrong token, mp3" 404 "$plain" "/feed/wrong-token/episodes/test-episode.mp3"
  check_status "no token, feed" 404 "$plain" "/feed/feed.xml"
  check_status "empty token, feed" 404 "$plain" "/feed//feed.xml"
  check_status "no token, mp3" 404 "$plain" "/episodes/test-episode.mp3"
  if (( WITH_TOKEN )); then
    check_status "cover with the right token" "200 image/png" '%{http_code} %{content_type}' "/feed/$FEED_TOKEN/$cover"
  fi
  check_status "cover with a wrong token" 404 "$plain" "/feed/wrong-token/$cover"
  if (( WITH_TOKEN )); then
    check_status "mp3 through the file route" 404 "$plain" "/feed/$FEED_TOKEN/test-episode.mp3"

    if ( set +o pipefail; printf 'url = "%s%s"\n' "$SERVICE_URL" "/feed/$FEED_TOKEN/feed.xml" \
      | curl -s --max-time 60 --config - | grep -q '<itunes:image' ); then
      say "check ok: the feed has itunes:image"
    else
      fail "the feed has no itunes:image"
    fi
  elif scoped; then
    say "checks with the feed token skipped (agents' mode and unattended mode never read it)"
  fi
}

step_checks() {
  # Every check runs and reports; one failure fails the run.
  STEP="checks"
  local part name
  progress "Running the checks (about 30 seconds)..."
  for part in $SEL; do
    if [[ $part == "workflow" ]]; then
      check_workflow
      continue
    fi
    name=$(service_of "$part")
    check_service "$name" "$(image_of "$part")"
    case $part in
      feed) check_feed "$name" ;;
      entry) check_wrong_token "$name" ;;
      ui-api) check_closed "$name" /links 403 ;;
      ui) check_closed "$name" / ;;
      step:*) check_closed "$name" / 403 ;;
    esac
  done
  progress_done
  (( CHECK_FAILED == 0 )) || die "a check failed"
}

release_link() {
  # The page of a new GitHub release, filled in: the maintainer publishes it,
  # which creates the tag. A failure here does not fail the deploy.
  local refs today tag n=2
  if ! refs=$(git ls-remote --tags origin); then
    say "No release link: could not read the tags of origin."
    return 0
  fi
  if grep -q "^${DEPLOY_SHA}"$'\t'"refs/tags/prod-" <<<"$refs"; then
    say "This commit already has a prod- tag: no release link."
    return 0
  fi
  today=$(date '+%Y-%m-%d')
  tag="prod-$today"
  while grep -qE $'\t'"refs/tags/${tag}(\^\{\})?\$" <<<"$refs"; do
    tag="prod-$today-$n"
    n=$((n + 1))
  done
  say "Release: ${RELEASES}?tag=${tag}&target=${DEPLOY_SHA}&title=${tag}"
  say "Publish it only after the check of prod (infra/prod-deploy.md)."
}

step_result() {
  STEP="result"
  say "Deployed environment: $ENVIRONMENT"
  say "Image tag: $COMMIT"
  if [[ $ENVIRONMENT == "prod" && -z $TAG ]]; then
    release_link
  fi
}

main() {
  trap on_exit EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  step_terminal "$@"
  step_checkout "$@"
  read_config
  step_commit
  step_confirm
  read_setup
  step_account
  step_settings
  step_build
  step_deploy
  step_files
  step_checks
  step_result
}

main "$@"
