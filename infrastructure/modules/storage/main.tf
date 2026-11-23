terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

# remote для DVC: датасет, подготовленные выборки и модели
resource "google_storage_bucket" "dvc" {
  project  = var.project_id
  name     = "${var.project_id}-dvc"
  location = var.region

  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  # старые версии объектов храню месяц, потом удаляются
  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 30
      with_state                 = "ARCHIVED"
    }
    action {
      type = "Delete"
    }
  }

  logging {
    log_bucket = google_storage_bucket.access_logs.name
  }
}

# журнал доступа к бакету DVC
resource "google_storage_bucket" "access_logs" {
  # checkov:skip=CKV_GCP_62:это и есть бакет для журналов, писать журнал самого себя бессмысленно
  # checkov:skip=CKV_GCP_78:журналы удаляются через 30 дней, версии им не нужны
  project  = var.project_id
  name     = "${var.project_id}-access-logs"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  lifecycle_rule {
    condition {
      age = 30
    }
    action {
      type = "Delete"
    }
  }
}

resource "google_artifact_registry_repository" "docker" {
  # checkov:skip=CKV_GCP_84:образы без секретов, хватает шифрования ключами Google по умолчанию
  project       = var.project_id
  location      = var.region
  repository_id = var.registry_name
  format        = "DOCKER"
  description   = "Образы credit scoring: api, frontend, trainer"

  # теги релизов не перезаписываются, staging и production берут один и тот же образ
  docker_config {
    immutable_tags = var.immutable_tags
  }

  cleanup_policy_dry_run = false

  cleanup_policies {
    id     = "keep-last-10"
    action = "KEEP"
    most_recent_versions {
      keep_count = 10
    }
  }

  cleanup_policies {
    id     = "delete-untagged"
    action = "DELETE"
    condition {
      tag_state  = "UNTAGGED"
      older_than = "604800s"
    }
  }
}
