#!/bin/bash
# The maintainer's one way to run Terraform on an environment (#350).
#
# Usage: ./terraform.sh --env dev|prod foundations|services plan|apply
#
# Never run by a session. The value of --env alone decides the folder, the state
# and the values: config/<env>/gcp.env, read as data (scripts/read-env.sh), given
# to Terraform as TF_VAR_<NAME>. The login is the gcloud login of the maintainer:
# only Terraform receives its access token.
#
# plan only reads, from any commit. apply needs a terminal and a clean checkout at
# a commit of main; it shows the plan, asks for the name of the environment and
# applies that plan.
# Runbooks: infra/terraform.md and infra/terraform-dev.md.
set +x
set -euo pipefail
umask 077

USAGE="usage: ./terraform.sh --env dev|prod foundations|services plan|apply"
PLAN_DIR=""
TOKEN=""

say() { printf '%s\n' "$*"; }
die() { printf 'terraform.sh: %s\n' "$*" >&2; exit 1; }
git() { command git -c core.hooksPath=/dev/null -c core.fsmonitor=false "$@"; }

# The plan file holds the values of the environment: it never stays.
cleanup() { if [[ -n $PLAN_DIR ]]; then rm -rf "${PLAN_DIR:?}"; fi; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

tf() { GOOGLE_OAUTH_ACCESS_TOKEN="$TOKEN" command terraform "-chdir=$FOLDER" "$@"; }

[[ -z ${AGENT_ROLE:-}${CLAUDECODE:-}${AGENT_GH_LOGIN:-} ]] \
  || die "refusing to run inside a Claude Code shell or a session preset"
[[ $# -eq 4 && $1 == "--env" && ($2 == "dev" || $2 == "prod") &&
  ($3 == "foundations" || $3 == "services") && ($4 == "plan" || $4 == "apply") ]] || die "$USAGE"
ENVIRONMENT=$2
PART=$3
ACTION=$4

if [[ $ACTION == "apply" ]]; then
  if ! { : </dev/tty; } 2>/dev/null || [[ ! -t 0 || ! -t 1 ]]; then
    die "apply needs a terminal"
  fi
fi

for tool in git gcloud terraform; do
  type -P "$tool" >/dev/null 2>&1 || die "missing tool: $tool"
done

cd "$(dirname "$0")"
ROOT=$PWD
if [[ $PART == "foundations" ]]; then
  FOLDER="infra/terraform/$ENVIRONMENT"
else
  FOLDER="infra/terraform/services-$ENVIRONMENT"
fi

# Nothing of the shell changes what Terraform reads, or which state it uses.
unset TF_CLI_ARGS TF_CLI_ARGS_init TF_CLI_ARGS_plan TF_CLI_ARGS_apply TF_DATA_DIR TF_WORKSPACE
unset GOOGLE_CREDENTIALS GOOGLE_BACKEND_CREDENTIALS GOOGLE_OAUTH_ACCESS_TOKEN GOOGLE_IMPERSONATE_SERVICE_ACCOUNT

source scripts/read-env.sh

# The other environment first: its project must not be this one.
other=prod
if [[ $ENVIRONMENT == "prod" ]]; then other=dev; fi
other_project=""
if read_gcp_env "$ROOT" "$other"; then
  other_project=$PROJECT_ID
elif [[ $ENV_ERROR != *" not found "* ]]; then
  die "$ENV_ERROR"
fi

read_gcp_env "$ROOT" "$ENVIRONMENT" || die "$ENV_ERROR"
require_vars "config/$ENVIRONMENT/gcp.env" PROJECT_ID REGION || die "$ENV_ERROR"
[[ $PROJECT_ID != "$other_project" ]] || die "dev and prod have the same PROJECT_ID"

for name in $GCP_ENV_NAMES; do
  unset "TF_VAR_$name"
  if [[ -n ${!name} ]]; then export "TF_VAR_$name=${!name}"; fi
done

if [[ $ACTION == "apply" ]]; then
  git fetch origin || die "could not fetch origin"
  dirty=$(git status --porcelain --untracked-files=all) || die "could not read the state of the working tree"
  [[ -z $dirty ]] || die "apply needs a clean working tree (untracked files included)"
  git merge-base --is-ancestor HEAD origin/main || die "apply needs a commit of main: HEAD is not in origin/main"
  say "Applying the code of commit $(git rev-parse --short=12 HEAD)"
  if [[ $(git rev-parse HEAD) != "$(git rev-parse origin/main)" ]]; then
    say "WARNING: this is not the latest main"
  fi
fi

say "Environment: $ENVIRONMENT, project: $PROJECT_ID, $PART"
TOKEN=$(gcloud auth print-access-token) || die "could not get an access token: log in with gcloud first"
[[ -n $TOKEN ]] || die "the access token is empty"

# -reconfigure: the state always belongs to the project of --env.
tf init -reconfigure -lockfile=readonly -input=false "-backend-config=bucket=${PROJECT_ID}-tfstate"

if [[ $ACTION == "plan" ]]; then
  tf plan -input=false
  exit 0
fi

PLAN_DIR=$(mktemp -d "${TMPDIR:-/tmp}/linkcast-terraform.XXXXXX")
status=0
tf plan -input=false -detailed-exitcode "-out=$PLAN_DIR/plan" || status=$?
case $status in
  0)
    say "No changes: nothing to apply."
    exit 0
    ;;
  2) ;;
  *) die "the plan failed" ;;
esac

printf 'Type %s to apply this plan: ' "$ENVIRONMENT"
answer=""
read -r answer </dev/tty || say ""
[[ $answer == "$ENVIRONMENT" ]] || die "not $ENVIRONMENT: nothing has changed"
tf apply -input=false "$PLAN_DIR/plan"
