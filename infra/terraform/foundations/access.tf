# The service accounts, their grants and the secrets. A grant is added on its own
# (_iam_member): Terraform never removes one that it did not create.
#
# The grants on a service (roles/run.invoker, IAP) come with the services.

locals {
  accounts = {
    feed     = local.config["FEED_SA"]
    step     = local.config["STEP_SA"]
    workflow = local.config["WORKFLOW_SA"]
    entry    = local.config["ENTRY_SA"]
    ui       = local.config["UI_SA"]
    ui_api   = local.config["UI_API_SA"]
  }
  member = { for key, account in google_service_account.account : key => "serviceAccount:${account.email}" }

  project_roles = {
    feed_datastore     = { account = "feed", role = "roles/datastore.viewer" }
    entry_workflows    = { account = "entry", role = "roles/workflows.invoker" }
    entry_datastore    = { account = "entry", role = "roles/datastore.user" }
    workflow_datastore = { account = "workflow", role = "roles/datastore.user" }
    step_aiplatform    = { account = "step", role = "roles/aiplatform.user" }
    step_datastore     = { account = "step", role = "roles/datastore.viewer" }
    ui_api_datastore   = { account = "ui_api", role = "roles/datastore.user" }
  }

  # Conditions of the storage grants, as in the runbooks.
  feed_objects     = "resource.name.startsWith('projects/_/buckets/${google_storage_bucket.feed.name}/objects/${var.environment}/')"
  welcome_objects  = "resource.name.startsWith('projects/_/buckets/${google_storage_bucket.feed.name}/objects/welcome/')"
  pipeline_objects = "resource.name.startsWith('projects/_/buckets/${google_storage_bucket.pipeline.name}/objects/${var.environment}/')"
  # A listing is checked on the bucket, which a folder cannot limit.
  list_bucket = "resource.type == 'storage.googleapis.com/Bucket' || "

  secrets = {
    feed_token = local.config["FEED_TOKEN_SECRET"]
    api_secret = local.config["API_SECRET_NAME"]
  }

  folder    = "linkcast-${var.environment}-folder"
  ui_folder = "linkcast-ui-${var.environment}-folder"

  bucket_grants = {
    feed_feed = {
      account = "feed", bucket = google_storage_bucket.feed.name, role = "roles/storage.objectViewer"
      title   = local.accounts.feed, expression = "${local.list_bucket}${local.feed_objects}"
    }
    workflow_pipeline = {
      account = "workflow", bucket = google_storage_bucket.pipeline.name, role = "roles/storage.objectUser"
      title   = local.folder, expression = local.pipeline_objects
    }
    step_pipeline = {
      account = "step", bucket = google_storage_bucket.pipeline.name, role = "roles/storage.objectUser"
      title   = local.folder, expression = local.pipeline_objects
    }
    step_feed = {
      account = "step", bucket = google_storage_bucket.feed.name, role = "roles/storage.objectUser"
      title   = local.folder, expression = local.feed_objects
    }
    ui_api_pipeline = {
      account = "ui_api", bucket = google_storage_bucket.pipeline.name, role = "roles/storage.objectUser"
      title   = local.ui_folder, expression = "${local.list_bucket}${local.pipeline_objects}"
    }
    ui_api_feed = {
      account = "ui_api", bucket = google_storage_bucket.feed.name, role = "roles/storage.objectUser"
      title   = local.ui_folder, expression = local.feed_objects
    }
    ui_api_welcome = {
      account = "ui_api", bucket = google_storage_bucket.feed.name, role = "roles/storage.objectViewer"
      title   = "linkcast-ui-welcome-folder", expression = local.welcome_objects
    }
  }
}

resource "google_service_account" "account" {
  for_each = local.accounts

  project      = var.project_id
  account_id   = each.value
  display_name = "LinkCast ${replace(each.key, "_", " ")} (${var.environment})"

  depends_on = [google_project_service.api]
}

# 7 grants on the project.
resource "google_project_iam_member" "grant" {
  for_each = local.project_roles

  project = var.project_id
  role    = each.value.role
  member  = local.member[each.value.account]
}

# 7 grants on the two buckets.
resource "google_storage_bucket_iam_member" "grant" {
  for_each = local.bucket_grants

  bucket = each.value.bucket
  role   = each.value.role
  member = local.member[each.value.account]

  condition {
    title      = each.value.title
    expression = each.value.expression
  }
}

# 1 grant on the dataset, added to its default access.
resource "google_bigquery_dataset_iam_member" "workflow" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.linkcast.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = local.member["workflow"]
}

# The secrets, with no value: a version would be in the state.
resource "google_secret_manager_secret" "secret" {
  for_each = local.secrets

  project   = var.project_id
  secret_id = each.value

  replication {
    auto {}
  }

  depends_on = [google_project_service.api]
}
