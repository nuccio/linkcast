# Variables of the runbook infra/setup.md.
#
# Copy this file to setup.sh in the root of the checkout (git ignores it), fill in
# the placeholders, and run `source setup.sh` in every new Cloud Shell session.
# Never commit, force-add or paste the filled copy anywhere: it holds real values.
# FEED_TOKEN and SERVICE_URL are not here on purpose; the runbook reads them from
# GCP into the shell.
export PROJECT_ID="<PROJECT_ID>"
export REGION="europe-west1"
export BUCKET_NAME="<BUCKET_NAME>"
export SA="linkcast-run@${PROJECT_ID}.iam.gserviceaccount.com"
export IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast:v1"
# The pipeline of issue #111 (see infra/pipeline.md): the bucket of its files.
export PIPELINE_BUCKET="<PIPELINE_BUCKET>"
