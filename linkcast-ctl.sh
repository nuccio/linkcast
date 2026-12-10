#!/bin/bash
# The maintainer's control tool for one LinkCast environment.
#
# Usage: ./linkcast-ctl.sh reset limits|work|episodes|history|all --env dev|prod [--dry-run]
#
# Needs PROJECT_ID, REGION, PIPELINE_BUCKET and BUCKET_NAME (`source setup.sh`)
# and Application Default Credentials. Runbook: infra/ctl.md.
set -euo pipefail

cd "$(dirname "$0")"
PYTHONPATH=src exec uv run --group ctl python -m linkcast.ctl "$@"
