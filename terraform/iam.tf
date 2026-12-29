data "google_project" "current" {
  project_id = var.project_id
}

resource "google_service_account" "advisor_runtime" {
  project      = var.project_id
  account_id   = "vehicle-advisor-runtime"
  display_name = "Vehicle Maintenance Advisor Cloud Run Runtime SA"
  description  = "Least-privilege service account for the Vehicle Maintenance and Recall Advisor."

  depends_on = [google_project_service.required_apis]
}

locals {
  runtime_project_roles = toset([
    "roles/aiplatform.user",
    "roles/datastore.user",
    "roles/dlp.user",
    "roles/modelarmor.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
  ])
}

resource "google_project_iam_member" "runtime_roles" {
  for_each = local.runtime_project_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.advisor_runtime.email}"
}

# Allow the Google-managed Model Armor service agent to read and run our DLP templates.
resource "google_project_iam_member" "model_armor_dlp_access" {
  project = var.project_id
  role    = "roles/dlp.user"
  member  = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-modelarmor.iam.gserviceaccount.com"

  depends_on = [google_project_service.required_apis]
}

resource "google_secret_manager_secret_iam_member" "booking_token_access" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.booking_partner_token.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.advisor_runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "audit_salt_access" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.audit_hash_salt.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.advisor_runtime.email}"
}
