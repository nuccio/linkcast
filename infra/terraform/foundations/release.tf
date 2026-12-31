# The release with one click (#356): a manual Cloud Build trigger that waits for
# the maintainer's approval, and the account its build runs as. The build has no
# connected repository: its step (release.sh) clones the public one and runs
# deploy.sh. The account is not an entry of local.accounts, which holds the six runtime accounts.

resource "google_service_account" "release" {
  project      = var.project_id
  account_id   = local.config["RELEASE_SA"]
  display_name = "LinkCast release (${var.environment})"

  depends_on = [google_project_service.api]
}

locals {
  release_member = "serviceAccount:${google_service_account.release.email}"
}

# 5 grants on the project.
resource "google_project_iam_member" "release" {
  for_each = toset([
    "roles/cloudbuild.builds.editor",
    "roles/logging.logWriter",
    "roles/run.developer",
    "roles/storage.bucketViewer",
    "roles/workflows.editor",
  ])

  project = var.project_id
  role    = each.value
  member  = local.release_member
}

# It pushes the images.
resource "google_artifact_registry_repository_iam_member" "release" {
  project    = var.project_id
  location   = var.region
  repository = google_artifact_registry_repository.linkcast.repository_id
  role       = "roles/artifactregistry.writer"
  member     = local.release_member
}

# The source and the logs of the image builds, under <environment>/build/ only.
resource "google_storage_bucket_iam_member" "release" {
  bucket = google_storage_bucket.pipeline.name
  role   = "roles/storage.objectAdmin"
  member = local.release_member

  condition {
    title      = "linkcast-release-build-folder"
    expression = "${local.list_bucket}resource.name.startsWith('projects/_/buckets/${google_storage_bucket.pipeline.name}/objects/${var.environment}/build/')"
  }
}

# 7 grants: it deploys what runs as the six runtime accounts, and runs the image
# builds as itself.
resource "google_service_account_iam_member" "release" {
  for_each = merge(
    { for key, account in google_service_account.account : key => account.name },
    { release = google_service_account.release.name },
  )

  service_account_id = each.value
  role               = "roles/iam.serviceAccountUser"
  member             = local.release_member
}

resource "google_cloudbuild_trigger" "release" {
  project         = var.project_id
  location        = var.region
  name            = "linkcast-release-${var.environment}"
  description     = "Deploys the latest main, or the tag _TAG, after approval"
  service_account = google_service_account.release.id

  approval_config {
    approval_required = true
  }

  # Never empty: the "Run" form shows them.
  substitutions = {
    _TAG      = "none"
    _SETTINGS = "unchanged"
  }

  build {
    timeout = "2400s"

    options {
      logging = "CLOUD_LOGGING_ONLY"
    }

    step {
      name   = "gcr.io/google.com/cloudsdktool/google-cloud-cli:596.0.2-slim@sha256:0e38c5b514e266f1852cbb4004cfbfe4a6661ceb618bb83d98d2859d062309f9"
      script = file("${path.module}/release.sh")
      # What is typed at "Run" reaches the script as a value, never as code.
      env = [
        "ENVIRONMENT=${var.environment}",
        "PROJECT_ID=${var.project_id}",
        "REGION=${var.region}",
        "BUCKET_NAME=${var.bucket_name}",
        "PIPELINE_BUCKET=${var.pipeline_bucket}",
        "TAG=$_TAG",
        "SETTINGS=$_SETTINGS",
      ]
    }
  }

  depends_on = [
    google_project_service.api,
    google_project_iam_member.release,
    google_artifact_registry_repository_iam_member.release,
    google_storage_bucket_iam_member.release,
    google_service_account_iam_member.release,
  ]
}
