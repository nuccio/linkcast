# The resources of dev that were created by hand, before Terraform (#345).
#
# The grants and the APIs are not here: adding one that exists changes nothing,
# while importing a missing one stops the plan.
#
# After the import these blocks do nothing. A new project has nothing to import:
# remove this file before the first plan.

import {
  for_each = module.foundations.accounts

  to = module.foundations.google_service_account.account[each.key]
  id = "projects/${var.PROJECT_ID}/serviceAccounts/${each.value}@${var.PROJECT_ID}.iam.gserviceaccount.com"
}

import {
  to = module.foundations.google_storage_bucket.feed
  id = "${var.PROJECT_ID}/${var.BUCKET_NAME}"
}

import {
  to = module.foundations.google_storage_bucket.pipeline
  id = "${var.PROJECT_ID}/${var.PIPELINE_BUCKET}"
}

import {
  for_each = module.foundations.secrets

  to = module.foundations.google_secret_manager_secret.secret[each.key]
  id = "projects/${var.PROJECT_ID}/secrets/${each.value}"
}

import {
  to = module.foundations.google_logging_project_exclusion.request_log
  id = "projects/${var.PROJECT_ID}/exclusions/linkcast-request-log"
}

import {
  to = module.foundations.google_logging_project_exclusion.ui_address
  id = "projects/${var.PROJECT_ID}/exclusions/linkcast-ui-address"
}

import {
  to = module.foundations.google_firestore_database.default
  id = "projects/${var.PROJECT_ID}/databases/(default)"
}

import {
  to = module.foundations.google_bigquery_dataset.linkcast
  id = "projects/${var.PROJECT_ID}/datasets/linkcast"
}

import {
  to = module.foundations.google_bigquery_table.step_runs
  id = "projects/${var.PROJECT_ID}/datasets/linkcast/tables/step_runs"
}

import {
  to = module.foundations.google_artifact_registry_repository.linkcast
  id = "projects/${var.PROJECT_ID}/locations/${var.REGION}/repositories/linkcast"
}
