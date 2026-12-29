# The foundations of one environment: what the services need, not the services
# (#276). The runbooks are infra/terraform.md and infra/terraform-dev.md. Only
# the maintainer runs plan and apply.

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

variable "billing_account" {
  type = string
}

# The newest images kept for each name: what a release can go back to without a
# new build (#350).
variable "images_kept" {
  type = number
}

locals {
  # The names of the service accounts and of the secrets are written only in
  # config/<environment>/app.env: its NAME=value lines are read here.
  config = {
    for line in split("\n", file("${path.module}/../../../config/${var.environment}/app.env")) :
    split("=", line)[0] => trim(split("=", line)[1], "\"")
    if can(regex("^[A-Z][A-Z0-9_]*=", line))
  }
}
