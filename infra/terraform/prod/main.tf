# The GCP project of prod. The runbook is infra/terraform.md: only the
# maintainer runs plan and apply.

terraform {
  required_version = "= 1.17.3"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "= 8.12.0"
    }
  }

  # The bucket is named on the command line of "terraform init".
  backend "gcs" {
    prefix = "linkcast"
  }
}

# The credentials are the token in GOOGLE_OAUTH_ACCESS_TOKEN. With the login of a
# person the Budget API needs to know the project that makes the request.
provider "google" {
  project               = var.PROJECT_ID
  region                = var.REGION
  billing_project       = var.PROJECT_ID
  user_project_override = true
}

# The names of the lines of config/prod/gcp.env (see config/prod/gcp.example.env).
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

variable "BILLING_ACCOUNT" {
  type = string
}

module "foundations" {
  source = "../foundations"

  environment     = "prod"
  project_id      = var.PROJECT_ID
  region          = var.REGION
  bucket_name     = var.BUCKET_NAME
  pipeline_bucket = var.PIPELINE_BUCKET
  billing_account = var.BILLING_ACCOUNT
}
