#!/bin/bash
# The tools of the evaluation dataset (#322).
#
# Usage: ./run.sh export-urls --env dev|prod   (the maintainer, from their own terminal)
#        ./run.sh fetch [--extra FILE]
#        ./run.sh titles
#        ./run.sh freeze
#        ./run.sh seal --planted RUN
#        ./run.sh generate --model M [--runs N]      (the maintainer: paid calls)
#        ./run.sh prompt                             (the prompts in use)
#        ./run.sh check RUN... [--judgements DIR...]
#        ./run.sh judge references|prepare|gemini|collect|plant|recall ...
#        ./run.sh compare --a RUN... --b RUN...
#
# The project files config/<env>/gcp.env are read as data by scripts/read-env.sh,
# never sourced or printed. The dataset is always in the dev feed bucket.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
cd "$here/../.."
source scripts/read-env.sh

usage() { sed -n '4,13p' "$here/run.sh" | cut -c3- >&2; exit 2; }
load() {
  read_gcp_env "$PWD" "$1" || { printf 'run.sh: %s\n' "$ENV_ERROR" >&2; exit 2; }
}

command=${1:-}
[[ $# -gt 0 ]] && shift
load dev
export DEV_PROJECT_ID=$PROJECT_ID DEV_BUCKET_NAME=$BUCKET_NAME
domains="${UI_DOMAIN},${FEED_DOMAIN},${ENTRY_DOMAIN},${WEBSITE_DOMAIN}"

case $command in
  export-urls)
    [[ $# -eq 2 && $1 == --env && ($2 == dev || $2 == prod) ]] || usage
    load "$2"
    export SOURCE_ENV=$2 SOURCE_PROJECT_ID=$PROJECT_ID
    export APP_DOMAINS="$domains,${UI_DOMAIN},${FEED_DOMAIN},${ENTRY_DOMAIN},${WEBSITE_DOMAIN}"
    script=("$here/export_urls.py")
    ;;
  fetch | titles | freeze | seal)
    script=("$here/dataset.py" "$command" "$@")
    ;;
  generate)
    script=("$here/generate.py" "$@")
    ;;
  prompt)
    script=("$here/generate.py" --show-prompt)
    ;;
  check)
    script=("$here/checks.py" "$@")
    ;;
  judge | compare)
    script=("$here/$command.py" "$@")
    ;;
  *) usage ;;
esac

export GRPC_ENABLE_FORK_SUPPORT=0
PYTHONPATH=src exec uv run --frozen -q python "${script[@]}"
