terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

# GitHub Actions получает короткоживущий токен по OIDC, JSON-ключей нет
resource "google_iam_workload_identity_pool" "github" {
  project                   = var.project_id
  workload_identity_pool_id = var.pool_id
  display_name              = "GitHub Actions"
}

resource "google_iam_workload_identity_pool_provider" "github" {
  # checkov:skip=CKV_GCP_125:checkov ждёт assertion.sub == одно значение, но sub разный у PR, main и environment; ограничиваю id репозитория, а аккаунты делю по subject
  project                            = var.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub OIDC"

  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository"    = "assertion.repository"
    "attribute.repository_id" = "assertion.repository_id"
    "attribute.ref"           = "assertion.ref"
    "attribute.event_name"    = "assertion.event_name"
  }

  # только мой репозиторий: имя и числовой id (имя можно занять после удаления),
  # и только ветка main или PR в неё
  attribute_condition = join(" && ", [
    "assertion.repository == \"${var.github_repository}\"",
    "assertion.repository_id == \"${var.github_repository_id}\"",
    "(assertion.ref == \"refs/heads/main\" || assertion.event_name == \"pull_request\")",
  ])

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

locals {
  pool = google_iam_workload_identity_pool.github.name
  # у репозиториев, созданных после 15.07.2026, sub в неизменяемом формате:
  # repo:<owner>@<owner_id>/<name>@<repo_id>:environment:<env>
  owner      = split("/", var.github_repository)[0]
  repo       = split("/", var.github_repository)[1]
  sub_prefix = "repo:${local.owner}@${var.github_owner_id}/${local.repo}@${var.github_repository_id}"
  deployers = {
    for env in ["staging", "production"] :
    env => "principal://iam.googleapis.com/${local.pool}/subject/${local.sub_prefix}:environment:${env}"
  }
}

# сборка: любые джобы репозитория, в том числе PR. Прав на кластеры нет
resource "google_service_account" "ci" {
  project      = var.project_id
  account_id   = "github-ci"
  display_name = "GitHub Actions: сборка образов"
}

resource "google_service_account_iam_member" "ci_wif" {
  service_account_id = google_service_account.ci.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${local.pool}/attribute.repository_id/${var.github_repository_id}"
}

# пуш образов только в свой репозиторий Artifact Registry
resource "google_artifact_registry_repository_iam_member" "ci_push" {
  project    = var.project_id
  location   = var.region
  repository = var.registry_id
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.ci.email}"
}

# dvc pull модели перед сборкой образа
resource "google_storage_bucket_iam_member" "ci_dvc_read" {
  bucket = var.dvc_bucket
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.ci.email}"
}

# деплой: отдельный аккаунт на каждое окружение, доступен только джобам
# с этим GitHub Environment. В IAM только подключение к кластеру,
# что можно делать внутри, задаёт RBAC в namespace (scripts/gke_platform.sh)
resource "google_service_account" "deployer" {
  for_each     = local.deployers
  project      = var.project_id
  account_id   = "github-deploy-${each.key}"
  display_name = "GitHub Actions: деплой в ${each.key}"
}

resource "google_service_account_iam_member" "deployer_wif" {
  for_each           = local.deployers
  service_account_id = google_service_account.deployer[each.key].name
  role               = "roles/iam.workloadIdentityUser"
  member             = each.value
}

resource "google_project_iam_member" "deployer_connect" {
  for_each = local.deployers
  project  = var.project_id
  role     = "roles/container.clusterViewer"
  member   = "serviceAccount:${google_service_account.deployer[each.key].email}"
}

# rollback проверяет, что образ с нужным тегом есть в реестре
resource "google_artifact_registry_repository_iam_member" "deployer_read" {
  for_each   = local.deployers
  project    = var.project_id
  location   = var.region
  repository = var.registry_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.deployer[each.key].email}"
}

# Cloud Build собирает тяжёлый GPU-образ бенчмарка внутри сети Google
resource "google_service_account" "cloud_build" {
  project      = var.project_id
  account_id   = "cloud-build"
  display_name = "Cloud Build (GPU-образ бенчмарка)"
}

resource "google_storage_bucket" "build_sources" {
  # checkov:skip=CKV_GCP_62:временные архивы исходников сборки, журнал доступа не нужен
  # checkov:skip=CKV_GCP_78:архивы удаляются через 7 дней, версии не нужны
  project  = var.project_id
  name     = "${var.project_id}-cloudbuild"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  lifecycle_rule {
    condition {
      age = 7
    }
    action {
      type = "Delete"
    }
  }
}

resource "google_storage_bucket_iam_member" "cloud_build_sources" {
  bucket = google_storage_bucket.build_sources.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.cloud_build.email}"
}

resource "google_storage_bucket_iam_member" "cloud_build_dvc_read" {
  bucket = var.dvc_bucket
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.cloud_build.email}"
}

resource "google_artifact_registry_repository_iam_member" "cloud_build_push" {
  project    = var.project_id
  location   = var.region
  repository = var.registry_id
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.cloud_build.email}"
}

resource "google_project_iam_member" "cloud_build_logs" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.cloud_build.email}"
}
