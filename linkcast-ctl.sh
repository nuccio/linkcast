#!/bin/bash
# The maintainer's control tool for one LinkCast environment.
#
# Usage: ./linkcast-ctl.sh reset limits|work|episodes|history|digest|all --env dev|prod [--dry-run]
#        ./linkcast-ctl.sh start|stop|status --env dev|prod
#        ./linkcast-ctl.sh digest show --env dev|prod [--date YYYY-MM-DD]
#
# Needs PROJECT_ID and REGION (`source setup.sh`); reset also needs
# PIPELINE_BUCKET, BUCKET_NAME and Application Default Credentials;
# start, stop and status call gcloud; digest show needs only PROJECT_ID and
# Application Default Credentials. Runbook: infra/ctl.md.
set -euo pipefail

cd "$(dirname "$0")"
PYTHONPATH=src exec uv run --group ctl python -m linkcast.ctl "$@"
