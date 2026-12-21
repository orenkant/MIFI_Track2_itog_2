# Сервисные аккаунты для подов через Workload Identity. Pool один на проект,
# поэтому в namespace есть имя окружения: иначе staging и production совпали бы.
# API в GCP не ходит (логи пишет в stdout), поэтому аккаунт GCP только у обучения.

locals {
  app_namespace = "credit-scoring-${var.environment}"
}

resource "google_service_account" "trainer" {
  project      = var.project_id
  account_id   = "${var.name}-trainer"
  display_name = "credit-scoring trainer (${var.environment})"
}

# переобучение читает данные и кладёт новые модели в DVC
resource "google_storage_bucket_iam_member" "trainer_dvc" {
  bucket = var.dvc_bucket
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.trainer.email}"
}

resource "google_service_account_iam_member" "trainer_wi" {
  service_account_id = google_service_account.trainer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[${local.app_namespace}/credit-scoring-trainer]"

  # пул svc.id.goog появляется вместе с первым кластером с Workload Identity
  depends_on = [google_container_cluster.this]
}
