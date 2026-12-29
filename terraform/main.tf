terraform {
  required_version = ">= 1.5.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "google" {
  project               = var.project_id
  region                = var.region
  billing_project       = var.project_id
  user_project_override = true
}

locals {
  required_services = toset([
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudtrace.googleapis.com",
    "dlp.googleapis.com",
    "firestore.googleapis.com",
    "iam.googleapis.com",
    "logging.googleapis.com",
    "modelarmor.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
  ])

  resolved_image = (
    var.container_image != ""
    ? var.container_image
    : "${var.region}-docker.pkg.dev/${var.project_id}/${var.artifact_repo_name}/${var.service_name}:latest"
  )
}

resource "google_project_service" "required_apis" {
  for_each = local.required_services

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "agent_repo" {
  project       = var.project_id
  location      = var.region
  repository_id = var.artifact_repo_name
  description   = "Container images for the Personal Vehicle Maintenance and Recall Advisor."
  format        = "DOCKER"

  depends_on = [google_project_service.required_apis]
}

resource "google_firestore_database" "memory_db" {
  count = var.create_firestore_database ? 1 : 0

  project                 = var.project_id
  name                    = var.firestore_database_id
  location_id             = var.region
  type                    = "FIRESTORE_NATIVE"
  delete_protection_state = "DELETE_PROTECTION_DISABLED"
  deletion_policy         = "DELETE"

  depends_on = [google_project_service.required_apis]
}

# Generate synthetic secret payloads dynamically so no static keys exist in source control.
resource "random_password" "synthetic_booking_token" {
  length  = 32
  special = false
}

resource "random_password" "synthetic_audit_salt" {
  length  = 32
  special = false
}

resource "google_secret_manager_secret" "booking_partner_token" {
  project   = var.project_id
  secret_id = "vehicle-advisor-booking-token"

  replication {
    auto {}
  }

  depends_on = [google_project_service.required_apis]
}

resource "google_secret_manager_secret_version" "booking_partner_token_v1" {
  secret      = google_secret_manager_secret.booking_partner_token.id
  secret_data = "syn_booking_${random_password.synthetic_booking_token.result}"
}

resource "google_secret_manager_secret" "audit_hash_salt" {
  project   = var.project_id
  secret_id = "vehicle-advisor-audit-salt"

  replication {
    auto {}
  }

  depends_on = [google_project_service.required_apis]
}

resource "google_secret_manager_secret_version" "audit_hash_salt_v1" {
  secret      = google_secret_manager_secret.audit_hash_salt.id
  secret_data = "syn_salt_${random_password.synthetic_audit_salt.result}"
}

resource "google_cloud_run_v2_service" "vehicle_advisor" {
  project             = var.project_id
  name                = var.service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.advisor_runtime.email
    timeout         = "300s"

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    containers {
      image = local.resolved_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }

      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "TRUE"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.vertex_location
      }
      env {
        name  = "FAST_MODEL"
        value = var.fast_model
      }
      env {
        name  = "REASONING_MODEL"
        value = var.reasoning_model
      }
      env {
        name  = "FIRESTORE_DATABASE"
        value = var.firestore_database_id
      }
      env {
        name  = "MODEL_ARMOR_LOCATION"
        value = var.region
      }
      env {
        name  = "MODEL_ARMOR_TEMPLATE"
        value = "projects/${var.project_id}/locations/${var.region}/templates/${google_model_armor_template.advisor_guardrail.template_id}"
      }
      env {
        name  = "ENABLE_CLOUD_DLP"
        value = tostring(var.enable_cloud_dlp)
      }
      env {
        name  = "ENABLE_CLOUD_TRACE"
        value = tostring(var.enable_cloud_trace)
      }
      env {
        name  = "BOOKING_PARTNER_SECRET_NAME"
        value = google_secret_manager_secret.booking_partner_token.secret_id
      }
      env {
        name  = "AUDIT_SALT_SECRET_NAME"
        value = google_secret_manager_secret.audit_hash_salt.secret_id
      }
      env {
        name = "BOOKING_PARTNER_API_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.booking_partner_token.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "AUDIT_HASH_SALT"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.audit_hash_salt.secret_id
            version = "latest"
          }
        }
      }

      liveness_probe {
        http_get {
          path = "/healthz"
        }
        initial_delay_seconds = 10
        period_seconds        = 30
      }
    }
  }

  depends_on = [
    google_project_service.required_apis,
    google_project_iam_member.runtime_roles,
    google_model_armor_template.advisor_guardrail,
    google_secret_manager_secret_iam_member.booking_token_access,
    google_secret_manager_secret_iam_member.audit_salt_access,
    google_secret_manager_secret_version.booking_partner_token_v1,
    google_secret_manager_secret_version.audit_hash_salt_v1,
  ]
}
