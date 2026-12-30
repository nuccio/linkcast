# shellcheck shell=bash
# The one reader of the project files of an environment, config/<env>/app.env
# and config/<env>/gcp.env (#288): NAME=value lines read as data, never sourced
# or executed. The scripts source this file, and the value of their --env alone
# chooses <env>. Every known name is emptied first, so a value of the shell is
# never used.
#
# A function that fails returns 1 with the reason in ENV_ERROR, which names the
# file and the line or the variable, never a value.

APP_ENV_NAMES="ENVIRONMENT MOCK_STEPS STEP_MAX_RETRIES STEP_TIMEOUT_SECONDS STEP_RETRY_WAIT_SECONDS
  STEP_MAX_INSTANCES STEP_CONCURRENCY DAILY_EPISODE_LIMIT TTS_VOICE REWRITE_MODEL FEED_TITLE COVER_FILE DIGEST_MAX_ITEMS
  FEED_TOKEN_SECRET API_SECRET_NAME FEED_SA STEP_SA WORKFLOW_SA ENTRY_SA UI_SA UI_API_SA AGENT_SA RELEASE_SA"
GCP_ENV_NAMES="PROJECT_ID REGION BUCKET_NAME PIPELINE_BUCKET BILLING_ACCOUNT WEBSITE_SITE_ID WEBSITE_DOMAIN WEBSITE_REDIRECT_DOMAINS AGENT_GOOGLE_ACCOUNT TEST_USER UI_DOMAIN FEED_DOMAIN ENTRY_DOMAIN"
ENV_ERROR=""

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

empty_names() {
  local name
  for name in "$@"; do
    unset "$name"
    printf -v "$name" '%s' ''
  done
}

require_vars() {
  # require_vars <file> <name>...: every name has a value.
  local file=$1 name
  shift
  for name in "$@"; do
    if [[ -z ${!name} ]]; then
      ENV_ERROR="$name is missing or empty in $file"
      return 1
    fi
  done
}

read_app_env() {
  # read_app_env <root of the checkout> <environment>: the tracked parameters.
  local root=$1 env=$2 file="config/$2/app.env" line number=0 pattern hint
  # shellcheck disable=SC2086
  empty_names $APP_ENV_NAMES
  if [[ ! -f $root/$file ]]; then
    ENV_ERROR="$file not found"
    return 1
  fi
  while IFS= read -r line || [[ -n $line ]]; do
    number=$((number + 1))
    [[ -z $line || $line == \#* ]] && continue
    if ! parse_assignment "$line"; then
      ENV_ERROR="line $number of $file is not NAME=value (no export; double quotes only around a whole value)"
      return 1
    fi
    hint=""
    case $P_NAME in
      FEED_TITLE) pattern='^[A-Za-z0-9 ()_-]+$' ;;
      ENVIRONMENT | MOCK_STEPS | STEP_MAX_RETRIES | STEP_TIMEOUT_SECONDS | STEP_RETRY_WAIT_SECONDS | STEP_MAX_INSTANCES | STEP_CONCURRENCY | TTS_VOICE) pattern='^[A-Za-z0-9,_-]*$' ;;
      DAILY_EPISODE_LIMIT | DIGEST_MAX_ITEMS) pattern='^[1-9][0-9]*$' hint=" (a positive integer)" ;;
      COVER_FILE) pattern='^[A-Za-z0-9._-]+\.png$' hint=" (a plain file name ending in .png)" ;;
      # A model id has dots.
      REWRITE_MODEL) pattern='^[a-z0-9][a-z0-9.-]{0,63}$' ;;
      # Names of secrets and service accounts (short names, no project id).
      FEED_TOKEN_SECRET | API_SECRET_NAME) pattern='^[a-z][a-z0-9-]{4,98}[a-z0-9]$' hint=" (lower-case letters, digits and hyphens)" ;;
      FEED_SA | STEP_SA | WORKFLOW_SA | ENTRY_SA | UI_SA | UI_API_SA | AGENT_SA | RELEASE_SA) pattern='^[a-z][a-z0-9-]{4,28}[a-z0-9]$' hint=" (lower-case letters, digits and hyphens)" ;;
      *)
        ENV_ERROR="line $number of $file sets $P_NAME, which is not a known variable"
        return 1
        ;;
    esac
    if [[ ! $P_VALUE =~ $pattern ]]; then
      ENV_ERROR="$P_NAME in $file has an invalid form$hint"
      return 1
    fi
    printf -v "$P_NAME" '%s' "$P_VALUE"
  done <"$root/$file"
  if [[ $ENVIRONMENT != "$env" ]]; then
    ENV_ERROR="ENVIRONMENT in $file is not $env"
    return 1
  fi
}

read_gcp_env() {
  # read_gcp_env <root of the checkout> <environment>: the real values, ignored by git.
  local root=$1 env=$2 file="config/$2/gcp.env" path line number=0 pattern common
  local host='([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}'
  # shellcheck disable=SC2086
  empty_names $GCP_ENV_NAMES
  path="$root/$file"
  # In a worktree the file is in the main checkout: read it there.
  if [[ ! -f $path ]]; then
    common=$(git -C "$root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || common=""
    if [[ -n $common && -f "$(dirname "$common")/$file" ]]; then
      path="$(dirname "$common")/$file"
      file=$path
    fi
  fi
  if [[ ! -f $path ]]; then
    ENV_ERROR="$file not found (copy config/$env/gcp.example.env to it)"
    return 1
  fi
  while IFS= read -r line || [[ -n $line ]]; do
    number=$((number + 1))
    [[ -z $line || $line == \#* ]] && continue
    if ! parse_assignment "$line"; then
      ENV_ERROR="line $number of $file is not NAME=value (no export; double quotes only around a whole value)"
      return 1
    fi
    case $P_NAME in
      PROJECT_ID) pattern='^[a-z][a-z0-9-]{4,28}[a-z0-9]$' ;;
      REGION) pattern='^[a-z]+-[a-z]+[0-9]+$' ;;
      BUCKET_NAME | PIPELINE_BUCKET) pattern='^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$' ;;
      # Terraform reads BILLING_ACCOUNT; verify reads TEST_USER; agents' mode reads AGENT_GOOGLE_ACCOUNT.
      BILLING_ACCOUNT | AGENT_GOOGLE_ACCOUNT | TEST_USER) pattern='' ;;
      # The custom domains (#298): a host name, or empty for the address of Cloud Run.
      UI_DOMAIN | FEED_DOMAIN | ENTRY_DOMAIN) pattern="^($host)?\$" ;;
      # The website (#291): Terraform reads them.
      WEBSITE_SITE_ID) pattern='^[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?$' ;;
      WEBSITE_DOMAIN) pattern="^$host\$" ;;
      WEBSITE_REDIRECT_DOMAINS) pattern="^$host(,$host)*\$" ;;
      # Values of the removed digest reader (#252): an old gcp.env may still hold them.
      DIGEST_PARENT_PAGE_ID | DIGEST_TITLE_PREFIX) continue ;;
      *)
        ENV_ERROR="line $number of $file sets $P_NAME, which is not a variable of config/$env/gcp.example.env"
        return 1
        ;;
    esac
    if [[ -n $pattern && ! $P_VALUE =~ $pattern ]]; then
      ENV_ERROR="$P_NAME in $file has an invalid form"
      return 1
    fi
    printf -v "$P_NAME" '%s' "$P_VALUE"
  done <"$path"
}
