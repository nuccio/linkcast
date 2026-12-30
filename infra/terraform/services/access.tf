# Who may call each service: 9 grants of roles/run.invoker. A grant is added on
# its own (_iam_member): Terraform never removes one that it did not create.

resource "google_cloud_run_v2_service_iam_member" "step" {
  for_each = toset(local.steps)

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.internal[each.value].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${local.account["workflow"]}"
}

resource "google_cloud_run_v2_service_iam_member" "ui_api" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.internal["ui_api"].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${local.account["ui"]}"
}

# IAP's own account calls the page; it exists once IAP has been turned on.
resource "google_cloud_run_v2_service_iam_member" "iap" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.ui.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:service-${data.google_project.this.number}@gcp-sa-iap.iam.gserviceaccount.com"
}

# The feed and the entry are public: a podcast app cannot sign in, and each
# request is checked by its token.
resource "google_cloud_run_v2_service_iam_member" "public" {
  for_each = local.public_services

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.public[each.key].name
  role     = "roles/run.invoker"
  member   = "allUsers"
}
