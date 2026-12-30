# The GCP project of prod. The runbook is infra/terraform.md: only the
# maintainer runs plan and apply.

terraform {
  required_version = "= 1.17.3"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "= 8.12.0"
    }
    # Only for the website: the resources of Firebase Hosting are not in "google".
    google-beta = {
      source  = "hashicorp/google-beta"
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

provider "google-beta" {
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

# The website (website.tf). The redirect domains are separated by commas.
variable "WEBSITE_SITE_ID" {
  type = string
}

variable "WEBSITE_DOMAIN" {
  type = string
}

variable "WEBSITE_REDIRECT_DOMAINS" {
  type = string
}

# Terraform does not use it: it is declared only because the file has that line.
variable "TEST_USER" {
  type    = string
  default = ""
}

# The custom domains (#298): the services and linkcast-ctl use them.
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

module "foundations" {
  source = "../foundations"

  environment     = "prod"
  project_id      = var.PROJECT_ID
  region          = var.REGION
  bucket_name     = var.BUCKET_NAME
  pipeline_bucket = var.PIPELINE_BUCKET
  billing_account = var.BILLING_ACCOUNT
  images_kept     = 10
}
