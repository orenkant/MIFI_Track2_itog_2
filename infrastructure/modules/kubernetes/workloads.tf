# Сервисные аккаунты для подов через Workload Identity. Pool один на проект,
# поэтому в namespace есть имя окружения: иначе staging и production совпали бы.

locals {
  app_namespace = "credit-scoring-${var.environment}"
}

resource "google_service_account" "api" {
  project      = var.project_id
  account_id   = "${var.name}-api"
  display_name = "credit-scoring API (${var.environment})"
}

resource "google_service_account" "trainer" {
  project      = var.project_id
  account_id   = "${var.name}-trainer"
  display_name = "credit-scoring trainer (${var.environment})"
}

# API только пишет метрики и логи, к данным доступа нет
resource "google_project_iam_member" "api" {
  for_each = toset(["roles/logging.logWriter", "roles/monitoring.metricWriter"])

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.api.email}"
}

# переобучение читает данные и кладёт новые модели в DVC
resource "google_storage_bucket_iam_member" "trainer_dvc" {
  bucket = var.dvc_bucket
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.trainer.email}"
}

resource "google_service_account_iam_member" "api_wi" {
  service_account_id = google_service_account.api.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[${local.app_namespace}/credit-scoring-api]"
}

resource "google_service_account_iam_member" "trainer_wi" {
  service_account_id = google_service_account.trainer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[${local.app_namespace}/credit-scoring-trainer]"
}
