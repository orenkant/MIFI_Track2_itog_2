terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # бакет создаётся заранее скриптом infrastructure/scripts/bootstrap_state.sh
  backend "gcs" {
    bucket = "credit-scoring-mlops-tfstate"
    prefix = "production"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region

  # Billing Budgets API с пользовательскими учётными данными требует quota project
  user_project_override = true
  billing_project       = var.project_id

  default_labels = {
    project     = "credit-scoring"
    environment = var.environment
    managed_by  = "terraform"
  }
}
