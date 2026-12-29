# Storage and data. The buckets and Firestore refuse to be deleted.

# The episodes and their transcripts.
resource "google_storage_bucket" "feed" {
  project                     = var.project_id
  name                        = var.bucket_name
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  deletion_policy             = "PREVENT"

  soft_delete_policy {
    retention_duration_seconds = 604800 # 7 days
  }

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.api]
}

# The working files of the pipeline, deleted after 30 days.
resource "google_storage_bucket" "pipeline" {
  project                     = var.project_id
  name                        = var.pipeline_bucket
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  deletion_policy             = "PREVENT"

  soft_delete_policy {
    retention_duration_seconds = 604800
  }

  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = 30
    }
  }

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.api]
}

resource "google_firestore_database" "default" {
  project                 = var.project_id
  name                    = "(default)"
  location_id             = var.region
  type                    = "FIRESTORE_NATIVE"
  delete_protection_state = "DELETE_PROTECTION_ENABLED"
  deletion_policy         = "PREVENT"

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.api]
}

resource "google_bigquery_dataset" "linkcast" {
  project    = var.project_id
  dataset_id = "linkcast"
  location   = var.region

  depends_on = [google_project_service.api]
}

resource "google_bigquery_table" "step_runs" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.linkcast.dataset_id
  table_id   = "step_runs"
  schema     = file("${path.module}/../../../src/linkcast/pipeline/step_runs.schema.json")
}

# The images. A "keep" policy alone deletes nothing, so a second one deletes the
# rest.
resource "google_artifact_registry_repository" "linkcast" {
  project       = var.project_id
  location      = var.region
  repository_id = "linkcast"
  format        = "DOCKER"

  cleanup_policy_dry_run = false

  cleanup_policies {
    id     = "keep-last-${var.images_kept}"
    action = "KEEP"
    most_recent_versions {
      keep_count = var.images_kept
    }
  }

  cleanup_policies {
    id     = "delete-others"
    action = "DELETE"
    condition {
      tag_state = "ANY"
    }
  }

  depends_on = [google_project_service.api]
}
