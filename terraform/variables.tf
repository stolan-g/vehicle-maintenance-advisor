variable "project_id" {
  description = "Target Google Cloud project ID."
  type        = string
}

variable "region" {
  description = "Google Cloud region for Artifact Registry, Firestore, Model Armor, and Cloud Run."
  type        = string
  default     = "us-central1"
}

variable "vertex_location" {
  description = "Vertex AI endpoint location for Gemini 3.x models."
  type        = string
  default     = "global"
}

variable "service_name" {
  description = "Cloud Run v2 service name."
  type        = string
  default     = "vehicle-maintenance-advisor"
}

variable "artifact_repo_name" {
  description = "Artifact Registry Docker repository ID."
  type        = string
  default     = "vehicle-advisor"
}

variable "container_image" {
  description = "Fully qualified container image URI deployed to Cloud Run."
  type        = string
  default     = ""
}

variable "fast_model" {
  description = "Gemini model used for fast routing, diagnostics, critique, and booking."
  type        = string
  default     = "gemini-3.8-flash"
}

variable "reasoning_model" {
  description = "Gemini model used for repair prioritization planning."
  type        = string
  default     = "gemini-3.1-pro-preview"
}

variable "firestore_database_id" {
  description = "Dedicated Firestore Native database ID for this project."
  type        = string
  default     = "vehicle-advisor-db"
}

variable "create_firestore_database" {
  description = "Set to false if the named Firestore database already exists."
  type        = bool
  default     = true
}

variable "model_armor_template_id" {
  description = "Google Cloud Model Armor template ID."
  type        = string
  default     = "vehicle-advisor-armor"
}

variable "enable_cloud_dlp" {
  description = "Enable Google Cloud DLP (Sensitive Data Protection) API redaction."
  type        = bool
  default     = true
}

variable "enable_cloud_trace" {
  description = "Enable OpenTelemetry Cloud Trace span export."
  type        = bool
  default     = true
}
