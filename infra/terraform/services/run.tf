# The nine services. lifecycle.ignore_changes cannot be computed, so there are
# three blocks of the same shape:
#   public   the feed and the entry, whose ingress linkcast-ctl start and stop set;
#   internal the steps and the backend of the page;
#   ui       the frontend, the only one with IAP, which reads the addresses of the
#            two other blocks.
# In all of them gcloud writes client, client_version, the image and the labels of
# the revision: they are ignored.

locals {
  public_services = {
    feed = {
      name        = "linkcast-feed-${var.environment}"
      account     = local.account["feed"]
      cpu         = "1"
      concurrency = 80
      env = {
        AUDIO_BUCKET = var.bucket_name
        AUDIO_PREFIX = "${var.environment}/"
        FEED_TITLE   = local.config["FEED_TITLE"]
        COVER_FILE   = local.config["COVER_FILE"]
      }
    }
    entry = {
      name    = "linkcast-entry-${var.environment}"
      account = local.account["entry"]
      cpu     = "1000m"
      # One request at a time, for the daily counter (#14).
      concurrency = 1
      env = {
        WORKFLOW            = "projects/${var.project_id}/locations/${var.region}/workflows/${local.workflow_name}"
        ENVIRONMENT         = var.environment
        DAILY_EPISODE_LIMIT = local.config["DAILY_EPISODE_LIMIT"]
        DIGEST_MAX_ITEMS    = local.config["DIGEST_MAX_ITEMS"]
        BACKEND_ACCOUNT     = local.account["ui_api"]
      }
    }
  }

  internal_services = merge(
    {
      for step in local.steps : step => {
        name        = "linkcast-step-${step}-${var.environment}"
        account     = local.account["step"]
        concurrency = tonumber(local.config["STEP_CONCURRENCY"])
        instances   = tonumber(local.config["STEP_MAX_INSTANCES"])
        timeout     = "600s"
        env = {
          STEP                 = step
          ENVIRONMENT          = var.environment
          MOCK_STEPS           = local.config["MOCK_STEPS"]
          PIPELINE_BUCKET      = var.pipeline_bucket
          FEED_BUCKET          = var.bucket_name
          TTS_VOICE            = local.config["TTS_VOICE"]
          REWRITE_MODEL        = local.config["REWRITE_MODEL"]
          GOOGLE_CLOUD_PROJECT = var.project_id
        }
      }
    },
    {
      ui_api = {
        name        = "linkcast-ui-api-${var.environment}"
        account     = local.account["ui_api"]
        concurrency = 8
        instances   = 1
        timeout     = "300s"
        env = {
          ENVIRONMENT     = var.environment
          PIPELINE_BUCKET = var.pipeline_bucket
          FEED_BUCKET     = var.bucket_name
          ENTRY_URL       = google_cloud_run_v2_service.public["entry"].uri
          IAP_AUDIENCE    = "/projects/${data.google_project.this.number}/locations/${var.region}/services/linkcast-ui-${var.environment}"
          # Not the .uri of the frontend, which reads the address of this service.
          PAGE_URL             = var.ui_domain != "" ? "https://${var.ui_domain}" : "https://linkcast-ui-${var.environment}-${data.google_project.this.number}.${var.region}.run.app"
          DAILY_EPISODE_LIMIT  = local.config["DAILY_EPISODE_LIMIT"]
          GOOGLE_CLOUD_PROJECT = var.project_id
        }
      }
    },
  )
}

resource "google_cloud_run_v2_service" "public" {
  for_each = local.public_services

  project             = var.project_id
  location            = var.region
  name                = each.value.name
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = true

  scaling {
    min_instance_count = 0
    max_instance_count = 1
  }

  template {
    service_account                  = each.value.account
    timeout                          = "300s"
    max_instance_request_concurrency = each.value.concurrency

    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    containers {
      image = local.initial_image

      ports {
        name           = "http1"
        container_port = 8080
      }

      resources {
        limits            = { cpu = each.value.cpu, memory = "512Mi" }
        cpu_idle          = true
        startup_cpu_boost = true
      }

      startup_probe {
        initial_delay_seconds = 0
        timeout_seconds       = 240
        period_seconds        = 240
        failure_threshold     = 1
        tcp_socket {
          port = 8080
        }
      }

      dynamic "env" {
        for_each = each.value.env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  lifecycle {
    ignore_changes = [
      ingress,
      client,
      client_version,
      template[0].containers[0].image,
      template[0].labels,
    ]
  }
}

resource "google_cloud_run_v2_service" "internal" {
  for_each = local.internal_services

  project             = var.project_id
  location            = var.region
  name                = each.value.name
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = true

  scaling {
    min_instance_count = 0
    max_instance_count = each.value.instances
  }

  template {
    service_account                  = each.value.account
    timeout                          = each.value.timeout
    max_instance_request_concurrency = each.value.concurrency

    scaling {
      min_instance_count = 0
      max_instance_count = each.value.instances
    }

    containers {
      image = local.initial_image

      ports {
        name           = "http1"
        container_port = 8080
      }

      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true
        startup_cpu_boost = true
      }

      startup_probe {
        initial_delay_seconds = 0
        timeout_seconds       = 240
        period_seconds        = 240
        failure_threshold     = 1
        tcp_socket {
          port = 8080
        }
      }

      dynamic "env" {
        for_each = each.value.env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].containers[0].image,
      template[0].labels,
    ]
  }
}

resource "google_cloud_run_v2_service" "ui" {
  project             = var.project_id
  location            = var.region
  name                = "linkcast-ui-${var.environment}"
  ingress             = "INGRESS_TRAFFIC_ALL"
  iap_enabled         = true
  deletion_protection = true

  scaling {
    min_instance_count = 0
    max_instance_count = 1
  }

  template {
    service_account                  = local.account["ui"]
    timeout                          = "300s"
    max_instance_request_concurrency = 8

    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    containers {
      image = local.initial_image

      ports {
        name           = "http1"
        container_port = 8080
      }

      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true
        startup_cpu_boost = true
      }

      startup_probe {
        initial_delay_seconds = 0
        timeout_seconds       = 240
        period_seconds        = 240
        failure_threshold     = 1
        tcp_socket {
          port = 8080
        }
      }

      env {
        name  = "ENVIRONMENT"
        value = var.environment
      }
      env {
        name  = "API_URL"
        value = google_cloud_run_v2_service.internal["ui_api"].uri
      }
      # The addresses that "Connections" shows.
      env {
        name  = "FEED_URL"
        value = var.feed_domain != "" ? "https://${var.feed_domain}" : google_cloud_run_v2_service.public["feed"].uri
      }
      env {
        name  = "ENTRY_URL"
        value = var.entry_domain != "" ? "https://${var.entry_domain}" : google_cloud_run_v2_service.public["entry"].uri
      }
    }
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].containers[0].image,
      template[0].labels,
    ]
  }
}
