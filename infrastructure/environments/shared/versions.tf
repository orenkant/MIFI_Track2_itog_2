terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }

  backend "gcs" {
    bucket = "credit-scoring-mlops-tfstate"
    prefix = "shared"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region

  default_labels = {
    project     = "credit-scoring"
    environment = "shared"
    managed_by  = "terraform"
  }
}
