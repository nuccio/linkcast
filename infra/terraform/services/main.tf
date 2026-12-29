# The settings of the services and of the workflow of one environment, and who may
# call each service (#350). The code that runs is not here: the images and the
# source of the workflow are put by deploy.sh. The runbooks are infra/terraform.md
# and infra/terraform-dev.md. Only the maintainer runs plan and apply.

variable "environment" {
  type = string
}

variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "bucket_name" {
  type = string
}

variable "pipeline_bucket" {
  type = string
}

# The custom domains (#298); empty means the address of Cloud Run.
variable "ui_domain" {
  type = string
}

variable "feed_domain" {
  type = string
}

variable "entry_domain" {
  type = string
}

# The project number is part of the address of a service and of the IAP identity.
data "google_project" "this" {
  project_id = var.project_id
}

locals {
  # config/<environment>/app.env, read as the foundations do.
  config = {
    for line in split("\n", file("${path.module}/../../../config/${var.environment}/app.env")) :
    split("=", line)[0] => trim(split("=", line)[1], "\"")
    if can(regex("^[A-Z][A-Z0-9_]*=", line))
  }

  # The accounts are created by the foundations, in another state.
  account = {
    for key, name in {
      feed     = local.config["FEED_SA"]
      step     = local.config["STEP_SA"]
      workflow = local.config["WORKFLOW_SA"]
      entry    = local.config["ENTRY_SA"]
      ui       = local.config["UI_SA"]
      ui_api   = local.config["UI_API_SA"]
    } : key => "${name}@${var.project_id}.iam.gserviceaccount.com"
  }

  steps         = ["extraction", "rewrite", "audio", "mp3", "feed"]
  workflow_name = "linkcast-episode-${var.environment}"

  # A new service starts with this sample image, until the first deploy.
  initial_image = "us-docker.pkg.dev/cloudrun/container/hello"
}
