# Cloud Run records the full address of every request. These exclusions must
# exist before the first deploy.

# The address of the feed holds the token.
resource "google_logging_project_exclusion" "request_log" {
  project = var.project_id
  name    = "linkcast-request-log"
  filter = trimspace(<<-END
    resource.type="cloud_run_revision"
    resource.labels.service_name="linkcast-feed-${var.environment}"
    log_id("run.googleapis.com/requests")
  END
  )

  depends_on = [google_project_service.api]
}

# Requests to the web page that carry the address of an article.
resource "google_logging_project_exclusion" "ui_address" {
  project = var.project_id
  name    = "linkcast-ui-address"
  filter = trimspace(<<-END
    resource.type="cloud_run_revision"
    resource.labels.service_name="linkcast-ui-${var.environment}"
    log_id("run.googleapis.com/requests")
    httpRequest.requestUrl=~"url(=|%3D)"
  END
  )

  depends_on = [google_project_service.api]
}
