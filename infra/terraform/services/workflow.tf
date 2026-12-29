# The settings of the workflow. Its source is put by deploy.sh, with the label
# "commit": the one below only creates a workflow that does not exist yet.

resource "google_workflows_workflow" "episode" {
  project             = var.project_id
  region              = var.region
  name                = local.workflow_name
  service_account     = "projects/${var.project_id}/serviceAccounts/${local.account["workflow"]}"
  source_contents     = file("${path.module}/../../../src/linkcast/pipeline/workflow.yaml")
  deletion_protection = true

  user_env_vars = merge(
    {
      ENVIRONMENT             = var.environment
      PIPELINE_BUCKET         = var.pipeline_bucket
      STEP_MAX_RETRIES        = local.config["STEP_MAX_RETRIES"]
      STEP_TIMEOUT_SECONDS    = local.config["STEP_TIMEOUT_SECONDS"]
      STEP_RETRY_WAIT_SECONDS = local.config["STEP_RETRY_WAIT_SECONDS"]
    },
    { for step in local.steps : "STEP_URL_${upper(step)}" => google_cloud_run_v2_service.internal[step].uri },
  )

  lifecycle {
    ignore_changes = [source_contents]
  }
}
