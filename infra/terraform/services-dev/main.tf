# The services of dev. The runbook is infra/terraform-dev.md: only the maintainer
# runs plan and apply, with ./terraform.sh.

terraform {
  required_version = "= 1.17.3"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "= 8.12.0"
    }
  }

  # The bucket is named on the command line of "terraform init". The state is
  # not the one of the foundations: a plan here cannot touch the data.
  backend "gcs" {
    prefix = "linkcast-services"
  }
}

# The credentials are the token in GOOGLE_OAUTH_ACCESS_TOKEN.
provider "google" {
  project               = var.PROJECT_ID
  region                = var.REGION
  billing_project       = var.PROJECT_ID
  user_project_override = true
  # deploy.sh replaces the labels of the workflow: a label added by the provider
  # would show as a change at the next plan.
  add_terraform_attribution_label = false
}

# The names of the lines of config/dev/gcp.env (see config/dev/gcp.example.env)
# that the services use.
variable "PROJECT_ID" {
  type = string
}

variable "REGION" {
  type = string
}

variable "BUCKET_NAME" {
  type = string
}

variable "PIPELINE_BUCKET" {
  type = string
}

variable "UI_DOMAIN" {
  type    = string
  default = ""
}

variable "FEED_DOMAIN" {
  type    = string
  default = ""
}

variable "ENTRY_DOMAIN" {
  type    = string
  default = ""
}

module "services" {
  source = "../services"

  environment     = "dev"
  project_id      = var.PROJECT_ID
  region          = var.REGION
  bucket_name     = var.BUCKET_NAME
  pipeline_bucket = var.PIPELINE_BUCKET
  ui_domain       = var.UI_DOMAIN
  feed_domain     = var.FEED_DOMAIN
  entry_domain    = var.ENTRY_DOMAIN
}
