# Google Cloud Sensitive Data Protection (DLP) and Model Armor templates.
# Model Armor uses these regional DLP templates to detect and scrub PII
# (phone numbers, emails, street addresses, VINs, and license plates) and
# screen prompts for prompt injection or jailbreak attempts.

resource "google_data_loss_prevention_inspect_template" "pii_inspect" {
  parent       = "projects/${var.project_id}/locations/${var.region}"
  template_id  = "${var.service_name}-pii-inspect"
  display_name = "Vehicle Advisor PII Inspect Template"
  description  = "Finds standard PII plus vehicle VINs and license plates."

  inspect_config {
    min_likelihood = "POSSIBLE"

    info_types {
      name = "PHONE_NUMBER"
    }
    info_types {
      name = "EMAIL_ADDRESS"
    }
    info_types {
      name = "STREET_ADDRESS"
    }

    # Standard 17-character VIN (RE2-safe pattern).
    custom_info_types {
      info_type {
        name = "VEHICLE_VIN"
      }
      likelihood = "LIKELY"
      regex {
        pattern = "\\b[1-9A-HJ-NPR-Z][A-HJ-NPR-Z0-9]{10}[0-9]{6}\\b"
      }
    }

    # Labeled license plate pattern (avoids matching recall IDs like REC-2026-BRK-014).
    custom_info_types {
      info_type {
        name = "LICENSE_PLATE"
      }
      likelihood = "LIKELY"
      regex {
        pattern = "(?i)plate(?:\\s*(?:number|#|no\\.?))?\\s*[:#-]?\\s*[A-Z0-9-]{5,8}"
      }
    }
  }

  depends_on = [google_project_service.required_apis]
}

resource "google_data_loss_prevention_deidentify_template" "pii_deidentify" {
  parent       = "projects/${var.project_id}/locations/${var.region}"
  template_id  = "${var.service_name}-pii-deidentify"
  display_name = "Vehicle Advisor PII De-identify Template"
  description  = "Replaces detected PII with bracketed info type tags."

  deidentify_config {
    info_type_transformations {
      transformations {
        info_types {
          name = "PHONE_NUMBER"
        }
        info_types {
          name = "EMAIL_ADDRESS"
        }
        info_types {
          name = "STREET_ADDRESS"
        }
        info_types {
          name = "VEHICLE_VIN"
        }
        info_types {
          name = "LICENSE_PLATE"
        }
        primitive_transformation {
          replace_with_info_type_config = true
        }
      }
    }
  }

  depends_on = [google_project_service.required_apis]
}

resource "google_model_armor_template" "advisor_guardrail" {
  project     = var.project_id
  location    = var.region
  template_id = var.model_armor_template_id

  filter_config {
    pi_and_jailbreak_filter_settings {
      filter_enforcement = "ENABLED"
      confidence_level   = "MEDIUM_AND_ABOVE"
    }

    malicious_uri_filter_settings {
      filter_enforcement = "ENABLED"
    }

    sdp_settings {
      advanced_config {
        inspect_template    = google_data_loss_prevention_inspect_template.pii_inspect.id
        deidentify_template = google_data_loss_prevention_deidentify_template.pii_deidentify.id
      }
    }
  }

  template_metadata {
    enforcement_type        = "INSPECT_AND_BLOCK"
    log_sanitize_operations = true
    log_template_operations = true
  }

  depends_on = [
    google_project_service.required_apis,
    google_project_iam_member.model_armor_dlp_access,
  ]
}
