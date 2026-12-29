output "cloud_run_service_url" {
  description = "Authenticated Cloud Run service URL (use gcloud run services proxy for local browser access)."
  value       = google_cloud_run_v2_service.vehicle_advisor.uri
}

output "runtime_service_account_email" {
  description = "Least-privilege runtime service account attached to Cloud Run."
  value       = google_service_account.advisor_runtime.email
}

output "artifact_registry_repository" {
  description = "Artifact Registry Docker repository path."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.agent_repo.repository_id}"
}

output "model_armor_template_name" {
  description = "Full resource name of the Cloud Model Armor template."
  value       = "projects/${var.project_id}/locations/${var.region}/templates/${google_model_armor_template.advisor_guardrail.template_id}"
}

output "secret_manager_secret_ids" {
  description = "Provisioned Secret Manager secret IDs."
  value = [
    google_secret_manager_secret.booking_partner_token.secret_id,
    google_secret_manager_secret.audit_hash_salt.secret_id,
  ]
}
